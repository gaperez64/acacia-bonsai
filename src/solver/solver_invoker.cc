#include "solver/solver_invoker.hh"

#include "error_msg.hh"
#include "posets/vectors/traits.hh"
#include "solver/accounting_identity.hh"
#include "solver/aiger_mode.hh"
#include "solver/ap_partition.hh"
#include "solver/bdd_config.hh"
#include "solver/closure_recurrence_provider.hh"
#include "solver/configured_components.hh"
#include "solver/controller_check.hh"
#include "solver/controller_writer.hh"
#include "solver/create_automaton.hh"
#include "solver/degenerate_io.hh"
#include "solver/diagnostics.hh"
#include "solver/forced_output_contradiction.hh"
#include "solver/formula_input.hh"
#include "solver/mealy_to_moore.hh"
#include "solver/obligation_helper.hh"
#include "solver/realizability_simplify.hh"
#include "solver/restriction_prepass.hh"
#include "solver/solve_game.hh"
#include "solver/spot_nba_fastpath.hh"
#include "solver/spot_worker_record.hh"
#if ACACIA_SPOT_GUARDED_BACKEND
# include "solver/spot_letter_oracle.hh"
#endif
#if ACACIA_COMPILE_DEMAND_PROVIDER
# include "solver/spot_lazy_worker.hh"
#endif
#include "solver/symmetry.hh"
#include "solver/symmetry_blocks.hh"
#include "solver/syntactic_bypass.hh"
#include "solver/synthesis_outputs.hh"
#include "solver/translator_options.hh"
#include "solver/unreal_safety_core_witnesses.hh"
#include "utils/push_aps.hh"
#include "utils/verbose.hh"
#include <string_view>
#include <unordered_set>

#include <algorithm>
#include <cassert>
#include <fstream>
#include <functional>
#include <iostream>
#include <memory>
#include <optional>
#include <ostream>
#include <ranges>
#include <spot/misc/optionmap.hh>
#include <spot/tl/formula.hh>
#include <spot/twa/twagraph.hh>
#include <spot/twaalgos/aiger.hh>
#include <spot/twaalgos/hoa.hh>
#include <spot/twaalgos/simulation.hh>
#include <spot/twaalgos/synthesis.hh>
#include <spot/twaalgos/translate.hh>
#include <spot/twaalgos/word.hh>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

namespace {
#define ACACIA_DIAG_STRINGIFY_INNER(x) #x
#define ACACIA_DIAG_STRINGIFY(x) ACACIA_DIAG_STRINGIFY_INNER (x)

  using utils::push_aps;

  enum class controller_conversion { none, delay_outputs, undo_input_shift };

  spot::aig_ptr convert_controller (const spot::aig_ptr& source,
                                    controller_conversion conversion) {
    if (conversion == controller_conversion::none)
      return source;
    return acacia::synthesis::mealy_to_moore (
        source, conversion == controller_conversion::undo_input_shift);
  }

#if ACACIA_ENABLE_DIAGNOSTICS
  size_t edge_count (const spot::const_twa_graph_ptr& aut) {
    size_t count = 0;
    if (aut == nullptr)
      return count;
    for (unsigned s = 0; s < aut->num_states (); ++s)
      for ([[maybe_unused]] const auto& e : aut->out (s))
        ++count;
    return count;
  }

  void observe_translated_automaton (const spot::const_twa_graph_ptr& aut) {
    if (auto* diag = acacia::diagnostics::current ()) {
      diag->aut_states = std::max<size_t> (diag->aut_states, aut->num_states ());
      diag->aut_edges = std::max<size_t> (diag->aut_edges, edge_count (aut));
    }
  }
#else
  [[maybe_unused]] void observe_translated_automaton (const spot::const_twa_graph_ptr&) {}
#endif

  std::string child_path (std::optional<UNREAL_X_T> check_unreal) {
    if (not check_unreal.has_value ())
      return "real";
    if (*check_unreal == UNREAL_X_FORMULA)
      return "unreal-formula";
    if (*check_unreal == UNREAL_X_AUTOMATON)
      return "unreal-automaton";
    return "unknown";
  }

  spot::twa_graph_ptr translate_with_diagnostics (
      spot::formula& formula, spot::translator& translator, TRANSLATION_PREF_T preference,
      const acacia::translation_identity* identity = nullptr) {
    try {
      return create_automaton (formula, translator, preference, identity);
    } catch (const std::bad_alloc&) {
      acacia::worker_stopped ("resource");
      throw;
    } catch (const std::exception& exception) {
      const std::string_view message {exception.what ()};
      acacia::worker_stopped (message.find ("Too many acceptance sets") != std::string_view::npos
                                  ? "resource"
                                  : "error");
      acacia::diagnostics::set_final_reason (message.find ("Too many acceptance sets") !=
                                                     std::string_view::npos
                                                 ? "translation-acceptance-set-limit"
                                                 : "translation-exception");
      throw;
    } catch (...) {
      acacia::worker_stopped ("error");
      throw;
    }
  }

  void print_no_output_aag (std::ostream& os, const std::vector<std::string>& input_aps) {
    os << "aag " << input_aps.size () << ' ' << input_aps.size () << " 0 0 0\n";
    for (size_t i = 0; i < input_aps.size (); ++i)
      os << 2 * (i + 1) << '\n';
    for (size_t i = 0; i < input_aps.size (); ++i)
      os << 'i' << i << ' ' << input_aps[i] << '\n';
  }

  bdd cube_for_state (const spot::aig_ptr& circuit, size_t state, unsigned n_latches) {
    bdd cube = bddtrue;
    for (unsigned bit = 0; bit < n_latches; ++bit) {
      bdd lit = circuit->latch_bdd (bit);
      cube &= ((state >> bit) & 1U) ? lit : !lit;
    }
    return cube;
  }

  unsigned aig_lit_for_bdd (const spot::aig_ptr& circuit, const bdd& func) {
    if (func == bddtrue)
      return spot::aig::aig_true ();
    if (func == bddfalse)
      return spot::aig::aig_false ();
    return circuit->encode_bdd (func);
  }

  void write_no_input_strategy (const std::vector<std::string>& output_aps,
                                const std::vector<std::vector<bool>>& values, size_t loop_start,
                                const std::string& synth_fname, controller_conversion conversion) {
    size_t capacity = 1;
    unsigned n_latches = 0;
    while (capacity < values.size ()) {
      capacity <<= 1;
      ++n_latches;
    }

    auto circuit =
        std::make_shared<spot::aig> (std::vector<std::string> {}, output_aps, n_latches);
    std::vector<bdd> state_cubes;
    state_cubes.reserve (values.size ());
    for (size_t state = 0; state < values.size (); ++state)
      state_cubes.push_back (cube_for_state (circuit, state, n_latches));

    for (size_t out = 0; out < output_aps.size (); ++out) {
      bdd func = bddfalse;
      for (size_t state = 0; state < values.size (); ++state)
        if (values[state][out])
          func |= state_cubes[state];
      circuit->set_output (out, aig_lit_for_bdd (circuit, func));
    }

    for (unsigned bit = 0; bit < n_latches; ++bit) {
      bdd func = bddfalse;
      for (size_t state = 0; state < values.size (); ++state) {
        size_t next = state + 1;
        if (next == values.size ())
          next = loop_start;
        if ((next >> bit) & 1U)
          func |= state_cubes[state];
      }
      circuit->set_next_latch (bit, aig_lit_for_bdd (circuit, func));
    }

    circuit = convert_controller (circuit, conversion);
    if (!acacia::synthesis::write_controller (synth_fname, circuit))
      throw std::runtime_error ("failed to write controller");
  }

  bool run_no_input_ltl (const std::vector<std::string>& output_aps, spot::formula spot_formula,
                         std::optional<UNREAL_X_T> check_unreal,
                         TRANSLATION_PREF_T translation_pref,
                         spot::postprocessor::optimization_level translation_effort,
                         const std::optional<std::string>& synth_fname,
                         controller_conversion conversion) {
    spot::bdd_dict_ptr dict = spot::make_bdd_dict ();
    if constexpr (ACACIA_BDD_MAX_INCREASE > 0)
      acacia::configure_bdd ();
    int owner = 0;
    struct owner_cleanup {
        spot::bdd_dict_ptr dict;
        int* owner;
        ~owner_cleanup () { dict->unregister_all_my_variables (owner); }
    } cleanup {dict, &owner};

    bdd all_outputs = bddtrue;
    std::vector<int> output_vars;
    output_vars.reserve (output_aps.size ());
    for (const std::string& ap : output_aps) {
      int v = dict->register_proposition (spot::formula::ap (ap), &owner);
      all_outputs &= bdd_ithvar (v);
      output_vars.push_back (v);
    }

    spot::option_map extra_options = acacia::translation::make_options ();

    spot::translator trans (dict, &extra_options);
    if (translation_effort != spot::postprocessor::High)
      trans.set_level (translation_effort);
    acacia::translation::validate_options (extra_options);
    if (acacia::diagnostics::support_demand_enabled ()) {
      std::ostringstream formula_text;
      formula_text << spot_formula;
      acacia::diagnostics::set_support_formula (formula_text.str ());
      acacia::diagnostics::snapshot ("support-before-translation");
    }
    spot::twa_graph_ptr aut;
    {
      ACACIA_DIAG_SCOPED_TIMER (translation_ms);
      aut = translate_with_diagnostics (spot_formula, trans, translation_pref);
    }
    observe_translated_automaton (aut);
    acacia::diagnostics::set_support_phase ("preprocessing");
    acacia::diagnostics::snapshot ("no-input-after-translation");

    spot::twa_word_ptr word = nullptr;
    if (aut->num_states () != 0)
      word = aut->accepting_word ();
    const bool satisfiable = static_cast<bool> (word);
    if (check_unreal.has_value ())
      return not satisfiable;
    if (not satisfiable)
      return false;

    if (synth_fname.has_value ()) {
      acacia::synthesis::await_selection (EXIT_CODE_REAL);
      word->simplify ();
      word->use_all_aps (all_outputs);

      std::vector<std::vector<bool>> values;
      auto add_letter = [&] (const bdd& letter) {
        bdd cube = bdd_satoneset (letter, all_outputs, bddtrue);
        std::vector<bool> row;
        row.reserve (output_vars.size ());
        for (int var : output_vars)
          row.push_back ((cube & bdd_ithvar (var)) != bddfalse);
        values.push_back (std::move (row));
      };
      for (const bdd& letter : word->prefix)
        add_letter (letter);
      const size_t loop_start = values.size ();
      for (const bdd& letter : word->cycle)
        add_letter (letter);

      if (values.empty ())
        values.push_back (std::vector<bool> (output_aps.size (), false));
      write_no_input_strategy (output_aps, values, loop_start, *synth_fname, conversion);
    }
    return true;
  }

  /**
   * This is the functor that calls our main algorithm on the given LTL
   * formula. Depending on whether we want to check realizability or
   * unrealizability (by changing between Mealy and Moore semantics via the
   * formula or the automaton), we apply different transformations on the
   * formula and resulting automaton. In addition, we make sure that the BDD
   * variables for the inputs are ordered first if checking realizability, and
   * after the variables for the outputs otherwise.
   */
  class run_one_ltl {
    private:
      const spot::bdd_dict_ptr dict;
      const std::vector<std::string> input_aps;
      const std::vector<std::string> output_aps;
      bdd all_inputs;
      bdd all_outputs;
      const VECTOR_ELT_T opt_k;
      const VECTOR_ELT_T opt_kmin;
      const VECTOR_ELT_T opt_kinc;
      const std::optional<UNREAL_X_T> check_unreal;
      const TRANSLATION_PREF_T translation_pref;
      const spot::postprocessor::optimization_level translation_effort;
      const SPOT_FAST_T spot_fast;
      const acacia::game_backend backend;
      const acacia::automaton_provider provider;
      const acacia::candidate_mode candidate;
      const std::size_t worker_count;
      const bool equivariance;
      spot::option_map extra_options {acacia::translation::make_options ()};
      const std::optional<std::string> synth_fname;
      const std::string& aiger_mode;
      const controller_conversion conversion;
      const std::string target_semantics;
      const std::vector<symmetry::indexed_family_hint>& indexed_family_hints;
      std::vector<acacia::synthesis::controller_builder> strats;
      const acacia::unreal_witnesses::records& weakening_records;

    public:
      /**
       * When constructing the runner, setup the dictionary of BDDs now.
       * It's important this happens now before we create any automaton
       * so that we can ensure that the inputs are ordered before the outputs
       * (recall we already swapped them if needed!)
       */
      run_one_ltl (spot::bdd_dict_ptr dict, const std::vector<std::string>& input_aps,
                   const std::vector<std::string>& output_aps, VECTOR_ELT_T opt_k,
                   VECTOR_ELT_T opt_kmin, VECTOR_ELT_T opt_kinc,
                   std::optional<UNREAL_X_T> check_unreal, TRANSLATION_PREF_T translation_pref,
                   spot::postprocessor::optimization_level translation_effort,
                   SPOT_FAST_T spot_fast, acacia::game_backend backend,
                   acacia::automaton_provider provider, acacia::candidate_mode candidate,
                   std::size_t worker_count, bool equivariance,
                   const std::optional<std::string>& synth_fname, const std::string& aiger_mode,
                   controller_conversion conversion,
                   const std::vector<symmetry::indexed_family_hint>& indexed_family_hints,
                   std::string target_semantics,
                   const acacia::unreal_witnesses::records& weakening_records)
        : dict {dict},
          input_aps {input_aps},
          output_aps {output_aps},
          opt_k {opt_k},
          opt_kmin {opt_kmin},
          opt_kinc {opt_kinc},
          check_unreal {check_unreal},
          translation_pref {translation_pref},
          translation_effort {translation_effort},
          spot_fast {spot_fast},
          backend {backend},
          provider {provider},
          candidate {candidate},
          worker_count {worker_count},
          equivariance {equivariance},
          synth_fname {synth_fname},
          aiger_mode {aiger_mode},
          conversion {conversion},
          target_semantics {std::move (target_semantics)},
          indexed_family_hints {indexed_family_hints},
          weakening_records {weakening_records} {
        // Create BDD "cubes" that represent the sets of inputs and outputs,
        // respectively. We associate them with this object when registering
        // them.
        all_inputs = bddtrue;
        all_outputs = bddtrue;
        for (std::string ap : input_aps) {
          const unsigned v = dict->register_proposition (spot::formula::ap (ap), this);
          all_inputs &= bdd_ithvar (v);
        }
        for (std::string ap : output_aps) {
          const unsigned v = dict->register_proposition (spot::formula::ap (ap), this);
          all_outputs &= bdd_ithvar (v);
        }
        verb_do (4, dict->dump (utils::vout));
      }

      ~run_one_ltl () {
        // These objects may be the last users of variables for interface APs
        // that do not occur in the formula. Release their BDD references
        // before unregistering this runner's dictionary ownership.
        strats.clear ();
        all_inputs = bddtrue;
        all_outputs = bddtrue;
        dict->unregister_all_my_variables (this);
        verb_do (4, dict->dump (utils::vout));
      }

      void synthesis (spot::formula spot_formula, std::vector<std::vector<std::string>> out_part) {
        assert (synth_fname.has_value ());
        acacia::synthesis::await_selection (EXIT_CODE_REAL);
        if (strats.empty () || strats.size () != out_part.size ())
          throw std::logic_error ("internal error: missing component strategies");
        // Spot's decomposition omits interface outputs absent from the formula.
        std::unordered_set<std::string> assigned;
        for (const auto& group : out_part)
          assigned.insert (group.begin (), group.end ());
        for (const auto& output : output_aps)
          if (!assigned.contains (output))
            out_part.front ().push_back (output);
        std::vector<spot::const_twa_graph_ptr> nonempty_strats;
        std::vector<std::vector<std::string>> nonempty_out_part;
        for (size_t i = 0; i < out_part.size (); ++i) {
          if (out_part[i].empty ())
            continue;
          nonempty_strats.push_back (strats[i] ());
          nonempty_out_part.push_back (std::move (out_part[i]));
        }

        if (nonempty_out_part.empty ()) {
          std::ofstream synthesis_file (*synth_fname);
          if (synthesis_file)
            print_no_output_aag (synthesis_file, input_aps);
          synthesis_file.close ();
          acacia::synthesis::controller_closed (bool (synthesis_file));
          return;
        }

        // Keep all interface propositions in the AIG.
        acacia::synthesis::validate_output_partition (nonempty_strats, nonempty_out_part);
        spot::aig_ptr mealy_aig = mealy_machines_to_aig (
            nonempty_strats, aiger_mode.c_str (), input_aps, nonempty_out_part);
        spot::aig_ptr output_aig = convert_controller (mealy_aig, conversion);
        if (!acacia::synthesis::write_controller (*synth_fname, output_aig))
          throw std::runtime_error ("failed to write controller");
#ifndef NDEBUG
        spot::print_hoa (std::cout, mealy_aig->as_automaton (false));
        spot_formula = spot::formula::Not (spot_formula);
        verb_do (2, vout << "Model checking result by checking intersection with " << spot_formula
                         << std::endl);
        spot::translator trans (dict, &extra_options);
        if (translation_effort != spot::postprocessor::High)
          trans.set_level (translation_effort);
        acacia::translation::validate_options (extra_options);
        spot::twa_graph_ptr aut;
        {
          ACACIA_DIAG_SCOPED_TIMER (translation_ms);
          const acacia::translation_identity identity {
              input_aps, output_aps, translation_pref_name (translation_pref),
              translation_effort_name (translation_effort),
              ACACIA_DIAG_STRINGIFY (AUT_PREPROCESSOR),
              check_unreal && *check_unreal == UNREAL_X_AUTOMATON};
          aut = translate_with_diagnostics (spot_formula, trans, translation_pref, &identity);
        }
        observe_translated_automaton (aut);
        acacia::diagnostics::snapshot ("synthesis-check-after-translation");
        const bool satisfies = acacia::synthesis::controller_satisfies (aut, mealy_aig);
        const bool valid = check_unreal.has_value () ? not satisfies : satisfies;
        assert (valid);

#endif
      }

      bool operator() (spot::formula spot_formula) {
        acacia::synthesis::controller_builder builder;
        acacia::synthesis::controller_capture deferred (
            synth_fname && acacia::synthesis::current_slot ? &builder : nullptr);
        if (auto* w = acacia::active_worker_record (); w && acacia::phase_records_enabled ()) {
          w->subjob = ++w->subjobs_executed;
          w->k = -1;
        }
        acacia::legacy_phase job ("subjob");
        // NOTE: realizability-preserving simplification (spot::realizability_
        // simplifier) is applied ONCE up front in run_ltl, on the original
        // spec in the standard (Mealy) frame, before the input/output swap --
        // so it is already baked into spot_formula here for every orientation.
        // It must NOT be re-applied on the swapped/X-shifted formula below:
        // the unreal paths feed the un-negated formula into an avoid/dual
        // game, so simplifying it in this frame answers the wrong question
        // and is unsound (it flipped realizable instances to UNREALIZABLE).
        if (check_unreal.has_value () and *check_unreal == UNREAL_X_FORMULA) {
          verb_do (2, vout << "Mealy-to-Moore: adding X to the inputs in the formula\n");
          acacia::formula_input::shift_inputs (spot_formula, input_aps);
        }

        if (not check_unreal.has_value ())
          spot_formula = spot::formula::Not (spot_formula);

        weakening_records.objective (spot_formula, "runner_objective");
        acacia::spot_records::Record capture;
        if (capture) {
          std::ostringstream text;
          text << spot_formula;
          capture.put ("worker_formula", text.str ());
          capture.list ("inputs", input_aps);
          capture.list ("outputs", output_aps);
          capture.put ("polarity", check_unreal ? "unreal" : "real");
          capture.put ("transform",
                       check_unreal ? (*check_unreal == UNREAL_X_FORMULA ? "formula" : "automaton")
                                    : "real");
          capture.put ("translation_pref", translation_pref_name (translation_pref));
          capture.put ("translation_effort", translation_effort_name (translation_effort));
          capture.put ("requested_provider", acacia::automaton_provider_name (provider));
          capture.put ("requested_backend",
                       acacia::active_worker_record ()
                           ? acacia::active_worker_record ()->requested_backend
                           : acacia::game_backend_name (backend));
          capture.put ("candidate_mode", acacia::candidate_mode_name (candidate));
          capture.put ("kmin", std::to_string (opt_kmin));
          capture.put ("kmax", std::to_string (opt_k));
          capture.put ("kinc", std::to_string (opt_kinc));
          acacia::spot_records::phase ("before-translation");
        }
        // Create the automaton for the formula we have prepared.
        if (acacia::is_guarded_backend (backend))
          verb_do (1, vout << "Captured worker_formula=" << spot_formula << std::endl);
        if (acacia::diagnostics::support_demand_enabled ()) {
          std::ostringstream formula_text;
          formula_text << spot_formula;
          acacia::diagnostics::set_support_formula (formula_text.str ());
          acacia::diagnostics::snapshot ("support-before-translation");
        }
        auto effective_backend = backend;
        spot::twa_graph_ptr aut;
        const bool recurrence = provider == acacia::automaton_provider::closure_recurrence;
        if (recurrence) {
          acacia::spot_records::route ("closure-recurrence",
                                       acacia::game_backend_name (effective_backend));
          acacia::legacy_phase constructing ("closure-recurrence");
          acacia::legacy_metric ("provider", "closure-recurrence");
          acacia::closure_recurrence::Counters counts;
          acacia::closure_recurrence::Options options;
          options.max_states = acacia::diagnostics::env_size (
              "ACACIA_SPOT_MAX_PROVIDER_STATES", options.max_states, true);
          options.max_bytes = acacia::diagnostics::env_size (
              "ACACIA_SPOT_MAX_PROVIDER_BYTES", acacia::obligation::rss_share (worker_count), true);
          options.hooks = std::make_shared<acacia::closure_buchi::Hooks> ();
          // Retained estimates include rows/caches and graph entries. RSS also
          // covers BDD storage, vector capacity and allocator overhead. Sample
          // every 1024 checkpoints, starting before normalization.
          options.hooks->memory_exhausted = [limit = options.max_bytes, checks = 0u] () mutable {
            return checks++ % 1024 == 0 && acacia::obligation::resident_bytes (getpid ()) > limit;
          };
          acacia::legacy_count ("max_provider_bytes", options.max_bytes);
          const auto built = acacia::closure_recurrence::build (spot_formula, dict, options, &counts);
          acacia::legacy_count ("branches", counts.branches);
          acacia::legacy_count ("recurrence_blocks", counts.blocks);
          acacia::legacy_count ("watches", counts.watches);
          acacia::legacy_count ("states", counts.states);
          acacia::legacy_count ("edges", counts.edges);
          acacia::legacy_count ("construction_ns", counts.construction_ns);
          if (const auto* graph = std::get_if<spot::twa_graph_ptr> (&built)) {
            aut = *graph;
            acacia::legacy_metric ("construction_result", "used");
            acacia::spot_records::put ("construction_result", "used");
          } else {
            const auto failure = std::get<acacia::closure_recurrence::Failure> (built);
            acacia::legacy_count ("failure_kind", static_cast<unsigned> (failure.kind));
            using F = acacia::closure_recurrence::FailureKind;
            const char* reason = "error";
            switch (failure.kind) {
              case F::unsupported_operator: reason = "unsupported_operator"; break;
              case F::normalization_limit:
              case F::branch_limit:
              case F::guard_limit:
              case F::state_limit:
              case F::row_limit:
              case F::memory_limit: reason = "resource"; break;
              case F::cancelled: reason = "cancelled"; break;
              default: break;
            }
            const bool inapplicable = failure.kind == F::unsupported_operator;
            if (inapplicable)
              acacia::worker_decline (reason);
            else
              acacia::worker_stopped (reason);
            const bool fallback = candidate == acacia::candidate_mode::fallback;
            acacia::legacy_metric ("construction_result", fallback ? "fallback" : "unknown");
            acacia::spot_records::put ("construction_result", fallback ? "fallback" : "unknown");
            std::cerr << "closure-recurrence UNKNOWN: construction failure="
                      << static_cast<unsigned> (failure.kind)
                      << (fallback ? "; fallback provider=frozen-graph\n" : "\n");
            constructing.finish (reason, !inapplicable);
            if (!fallback)
              return acacia::diagnostics::finish (false, "closure-recurrence-inconclusive");
            acacia::spot_records::route ("frozen_fallback",
                                         acacia::game_backend_name (effective_backend));
            acacia::spot_records::put (
                "fallback", std::string ("frozen-graph:") + acacia::game_backend_name (effective_backend));
            acacia::spot_records::phase ("fallback-translation");
          }
        }
        const bool fallback_translation = !aut && provider != acacia::automaton_provider::frozen_graph;
#if ACACIA_COMPILE_DEMAND_PROVIDER
        if (!recurrence && provider != acacia::automaton_provider::frozen_graph) {
          assert ((!check_unreal || *check_unreal == UNREAL_X_FORMULA) && !synth_fname);
          // This is the EXACT spot::formula the eager worker passes below to
          // create_automaton(). The lazy branch performs no further adaptation.
          if (acacia::is_closure_provider (provider))
            acacia::spot_lazy_worker::capture_boundary (
                spot_formula, input_aps, output_aps, target_semantics,
                acacia::spot_lazy_game::Reporter {[] (const auto& key, const auto& value) {
                  acacia::spot_records::put (key, value);
                }});
          acacia::spot_records::route (acacia::automaton_provider_name (provider),
                                       acacia::game_backend_name (effective_backend));
          const auto result = acacia::spot_lazy_worker::solve (
              spot_formula, dict, all_inputs, all_outputs, opt_kmin, opt_k, opt_kinc,
              acacia::is_closure_provider (provider) ? acacia::spot_candidate_limits ()
                                                     : acacia::spot_taa_candidate_limits (),
              provider);
          if (result == acacia::spot_lazy_worker::Outcome::win)
            return acacia::diagnostics::finish (
                true, std::string (acacia::automaton_provider_name (provider)) + "-verified-win");
          if (result != acacia::spot_lazy_worker::Outcome::unknown or
              candidate == acacia::candidate_mode::only || acacia::is_closure_provider (provider))
            return acacia::diagnostics::finish (
                false, std::string (acacia::automaton_provider_name (provider)) + "-inconclusive");
          // Release all candidate objects before rebuilding the existing graph
          // and preprocessing. No materialization of the lazy provider occurs.
          std::cerr << acacia::automaton_provider_name (provider)
                    << " UNKNOWN: fallback provider=frozen-graph backend=backward; "
                       "rebuilding translation and preprocessing from captured worker formula; "
                       "lazy_materialization=none\n";
          effective_backend = acacia::game_backend::backward;
          acacia::spot_records::route ("frozen_fallback", "backward");
          acacia::spot_records::put ("fallback", "frozen-graph:backward");
          acacia::spot_records::phase ("fallback-translation");
          acacia::diagnostics::set_support_backend ("backward");
        }
#endif
        // Both materialized providers share the same preprocessing and game entry point.
        const char* graph_provider = aut ? "closure-recurrence" : "frozen-graph";
        acacia::legacy_metric ("graph_provider", graph_provider);
        acacia::spot_records::put ("provider", graph_provider);
        const auto fallback_started = fallback_translation ? std::chrono::steady_clock::now ()
                                                          : std::chrono::steady_clock::time_point {};
        if (!aut) {
          spot::translator trans (dict, &extra_options);
          if (translation_effort != spot::postprocessor::High)
            trans.set_level (translation_effort);
          acacia::translation::validate_options (extra_options);
          ACACIA_DIAG_SCOPED_TIMER (translation_ms);
          const acacia::translation_identity identity {
              input_aps, output_aps, translation_pref_name (translation_pref),
              translation_effort_name (translation_effort),
              ACACIA_DIAG_STRINGIFY (AUT_PREPROCESSOR),
              check_unreal && *check_unreal == UNREAL_X_AUTOMATON};
          aut = translate_with_diagnostics (spot_formula, trans, translation_pref, &identity);
        }
        if (fallback_translation)
          std::cerr << acacia::automaton_provider_name (provider) << " fallback translation_ms="
                    << std::chrono::duration<double, std::milli> (
                           std::chrono::steady_clock::now () - fallback_started)
                           .count ()
                    << '\n';
        acacia::spot_records::phase ("preprocessing");
        observe_translated_automaton (aut);
        acacia::diagnostics::set_support_phase ("preprocessing");
        acacia::diagnostics::snapshot ("after-translation");

        // If unreal but we haven't pushed inputs yet using X on formula.
        if (check_unreal.has_value () and *check_unreal == UNREAL_X_AUTOMATON) {
          verb_do (2, vout << "Pushing the inputs in the automaton\n");
          acacia::legacy_phase pushing ("input-push");
          acacia::legacy_graph (aut, "input_");
          utils::push_aps_observation observation;
          aut = push_aps (aut, all_inputs, all_outputs, utils::push_aps_max_states,
                          utils::push_aps_max_edges,
                          acacia::phase_records_enabled () ? &observation : nullptr);
          if (acacia::phase_records_enabled ())
            observation.publish ();
          acacia::legacy_graph (aut, "output_");
          pushing.finish (observation.limit_reason, aut == nullptr);
          if (aut == nullptr) {
            verb_do (1, vout << "Input-push expansion limit reached; inconclusive\n");
            return acacia::diagnostics::finish (false, "input-push-limit");
          }
          if (aut->num_states () > 0 and not aut->prop_state_acc ().is_true ()) {
            [[maybe_unused]] const auto old_states = aut->num_states ();
            acacia::legacy_phase lowering ("input-push-lowering");
            acacia::legacy_graph (aut, "input_");
            aut = spot::sbacc (aut);
            acacia::legacy_graph (aut, "output_");
            verb_do (1,
                     vout << "Converted pushed automaton to state-based acceptance: " << old_states
                          << " -> " << aut->num_states () << " states." << std::endl);
          }
          observe_translated_automaton (aut);
          acacia::diagnostics::snapshot ("after-input-push");
        }

        // The (negated/X-modified) formula can translate to a 0-state
        // automaton when its language is empty. Downstream code calls
        // aut->get_init_state_number(), which throws on such an automaton.
        // On the realizability path the formula has been negated, so an
        // empty language means the original spec is a tautology -> REAL.
        // On the unrealizability paths we cannot soundly map an empty
        // language to UNREAL (see issue #109 for the proper fast-path
        // pre-check), so we return inconclusive there.
        if (aut->num_states () == 0) {
          verb_do (1, vout << "Automaton from translator is empty (formula unsat); "
                           << (check_unreal.has_value () ? "inconclusive on unreal path"
                                                         : "spec is valid, realizable")
                           << std::endl);
          return acacia::diagnostics::finish (not check_unreal.has_value (),
                                              "empty-translated-automaton");
        }

#if ACACIA_ENABLE_DIAGNOSTICS
        if (acacia::diagnostics::alphabet_census_only ()) {
          (void) (IOS_PRECOMPUTER::make (aut, all_inputs, all_outputs)) ();
          return acacia::diagnostics::finish (false, "alphabet-census-only");
        }
#endif

        const bool want_controller_strategy =
            synth_fname.has_value () and
            (not check_unreal.has_value () or *check_unreal == UNREAL_X_FORMULA);
        // Invariant: only retired extended attempts installed checking_candidate;
        // basic/off always used spot_fast and the ordinary AP partition below.
        auto fast = acacia::spot_fastpath::try_spot_nba_fast_path (
            aut, all_outputs, want_controller_strategy, spot_fast);
#if ACACIA_ENABLE_DIAGNOSTICS
        if (auto* diag = acacia::diagnostics::current ()) {
          if (fast.classification_ran) {
            diag->fast_class =
                std::string (acacia::spot_fastpath::detail::class_name (fast.classification));
            diag->fast_class_ms += fast.classification_ms;
            diag->fast_solve_ms += fast.solve_ms;
            diag->fast_verdict =
                fast.conclusive
                    ? (fast.current_output_player_wins ? "solved-winning" : "solved-losing")
                    : "fallback";
          }
          else {
            diag->fast_class = "off";
            diag->fast_verdict = "fallback";
          }
        }
#endif
        if (fast.conclusive) {
          // Credit the verdict to Spot rather than to the arm's starting route.
          acacia::spot_records::route ("spot_fast", "spot");
          if (fast.strategy.has_value ()) {
            assert (want_controller_strategy);
            strats.push_back (builder ? std::move (builder)
                                      : acacia::synthesis::controller_builder {
                                            [strategy = *fast.strategy] { return strategy; }});
          }
          verb_do (1, vout << "Spot NBA fast path returning " << fast.current_output_player_wins
                           << "\n");
          return acacia::diagnostics::finish (fast.current_output_player_wins, "spot-fast-path");
        }
        acacia::diagnostics::snapshot ("after-spot-fast");

        {
#if ACACIA_ENABLE_DIAGNOSTICS
          auto* diag = acacia::diagnostics::current ();
          if (diag != nullptr) {
            diag->preprocessor = ACACIA_DIAG_STRINGIFY (AUT_PREPROCESSOR);
            diag->preproc_states_before = aut->num_states ();
            diag->preproc_edges_before = edge_count (aut);
          }
          acacia::diagnostics::scoped_timer timer (diag ? &diag->preproc_ms : nullptr);
#endif
          acacia::legacy_phase preprocessing ("preprocessing");
          acacia::legacy_graph (aut, "input_");
          AUT_PREPROCESSOR::make (aut, all_inputs, all_outputs, opt_k) ();
          acacia::legacy_graph (aut, "output_");
#if ACACIA_ENABLE_DIAGNOSTICS
          if (diag != nullptr) {
            diag->preproc_states_after = aut->num_states ();
            diag->preproc_edges_after = edge_count (aut);
          }
#endif
        }
#if ACACIA_ENABLE_DIAGNOSTICS
        const auto census_mode = acacia::diagnostics::preprocessing_census ();
        if (auto* diag = acacia::diagnostics::current ();
            diag != nullptr and
            census_mode != acacia::diagnostics::preprocessing_census_mode::off) {
          if (not aut->prop_state_acc ().is_true ()) {
            acacia::diagnostics::snapshot (
                "preprocessing-census-skipped-transition-based-acceptance");
          }
          else {
            {
              acacia::diagnostics::scoped_timer timer (&diag->simulation_census_ms);
              const auto reduced = spot::reduce_direct_sim_sba (aut);
              diag->simulation_states_after = reduced->num_states ();
              diag->simulation_states_removed = aut->num_states () > reduced->num_states ()
                                                    ? aut->num_states () - reduced->num_states ()
                                                    : 0;
            }
            acacia::diagnostics::snapshot ("after-simulation-census");
          }
        }
#endif
        acacia::diagnostics::snapshot ("after-preprocessing");

#if ACACIA_ENABLE_DIAGNOSTICS
        if (census_mode == acacia::diagnostics::preprocessing_census_mode::census_only)
          return acacia::diagnostics::finish (false, "census-only");
#endif

        // surely_losing can flush every reachable state and leave the
        // automaton empty after purging. Map this to inconclusive on
        // both paths rather than crashing downstream.
        if (aut->num_states () == 0) {
          acacia::diagnostics::set_support_graph (aut);
          verb_do (1, vout << "Automaton is empty after preprocessing; inconclusive\n");
          return acacia::diagnostics::finish (false, "empty-after-preprocessing");
        }

        {
          acacia::legacy_phase booleanizing ("booleanization");
          posets::vectors::bool_threshold = (boolean_states::forward_saturation::make (aut, opt_k)) ();
          acacia::legacy_graph (aut);
          acacia::legacy_count ("numeric_dimensions", posets::vectors::bool_threshold);
          acacia::legacy_count ("boolean_dimensions",
                                aut->num_states () - posets::vectors::bool_threshold);
        }
        // Boolean-state discovery can renumber the graph. Out-degrees must
        // use the same final source coordinates as the ranks and actions.
        acacia::diagnostics::set_support_graph (aut);
#if ACACIA_ENABLE_DIAGNOSTICS
        if (auto* diag = acacia::diagnostics::current ())
          diag->bool_threshold = posets::vectors::bool_threshold;
#endif
        acacia::diagnostics::snapshot ("before-solve");
        verb_do (1, vout << "Found " << posets::vectors::bool_threshold << " boolean states.\n");
        // B2 (§8.2) structural-feature capture: N/E/I/O/B/Dmax from the final,
        // preprocessed frozen automaton, before any backend-specific action
        // table. Diagnostic-only (behind -v); no cost when not requested.
        verb_do (1, {
          std::size_t dmax = 0;
          for (unsigned s = 0; s < aut->num_states (); ++s) {
            std::size_t degree = 0;
            for ([[maybe_unused]] const auto& e : aut->out (s))
              ++degree;
            dmax = std::max (dmax, degree);
          }
          vout << "Structural features: N=" << aut->num_states () << " E=" << aut->num_edges ()
               << " I=" << input_aps.size () << " O=" << output_aps.size ()
               << " B=" << posets::vectors::bool_threshold << " Dmax=" << dmax << std::endl;
        });
        verb_do (4, dict->dump (utils::vout));

        if (fallback_translation)
          std::cerr << acacia::automaton_provider_name (provider) << " fallback rebuild_ms="
                    << std::chrono::duration<double, std::milli> (
                           std::chrono::steady_clock::now () - fallback_started)
                           .count ()
                    << '\n';
        assert (not synth_fname.has_value () or not check_unreal.has_value () or
                *check_unreal == UNREAL_X_FORMULA);
        acacia::spot_records::route ("solve_game", acacia::game_backend_name (effective_backend));
        std::optional<spot::twa_graph_ptr> maybe_strat;
        {
          ACACIA_DIAG_SCOPED_TIMER (solve_ms);
          const auto partition =
              acacia::project_ap_partition (aut->ap_vars (), all_inputs, all_outputs);
          maybe_strat =
              solve_game (aut, opt_k, opt_kmin, opt_kinc, partition.inputs, partition.outputs,
                          synth_fname.has_value (), indexed_family_hints, effective_backend,
                          candidate, equivariance);
        }
        if (maybe_strat.has_value ()) {
          if (synth_fname.has_value ())
            strats.push_back (builder ? std::move (builder)
                                      : acacia::synthesis::controller_builder {
                                            [strategy = *maybe_strat] { return strategy; }});
          return acacia::diagnostics::finish (true, "solve-game");
        }
        else {
          return acacia::diagnostics::finish (false, "solve-game-inconclusive");
        }
      }
  };

  std::optional<bool> try_degenerate_io (const std::vector<std::string>& input_aps,
                                         const std::vector<std::string>& output_aps,
                                         const spot::formula& spot_formula,
                                         std::optional<UNREAL_X_T> check_unreal,
                                         TRANSLATION_PREF_T translation_pref,
                                         spot::postprocessor::optimization_level translation_effort,
                                         const std::optional<std::string>& synth_fname,
                                         controller_conversion conversion) {
    // Degenerate alphabets are language questions, not games.  Keep this in the
    // original Mealy frame, after realizability simplification and before the
    // unreal workers swap I/O.  Strategy-producing no-input requests retain the
    // existing lasso-to-AIG path; this fast path is intentionally decision-only.
    if (input_aps.empty () and synth_fname.has_value () and
        not(check_unreal.has_value () and *check_unreal == UNREAL_X_FORMULA))
      return std::optional<bool> {acacia::diagnostics::finish (
          run_no_input_ltl (output_aps, spot_formula, check_unreal, translation_pref,
                            translation_effort, synth_fname, conversion),
          "no-input-ltl-synthesis")};

    if (not synth_fname.has_value () and (input_aps.empty () or output_aps.empty ())) {
      acacia::degenerate_io::verdict direct;
      {
        ACACIA_DIAG_SCOPED_TIMER (translation_ms);
        direct = acacia::degenerate_io::try_direct (spot_formula, input_aps, output_aps,
                                                    translation_pref, translation_effort);
      }
      assert (direct != acacia::degenerate_io::verdict::unknown);
      const bool child_matches =
          acacia::syntactic_bypass::matches_worker (direct, check_unreal.has_value ());
      return std::optional<bool> {acacia::diagnostics::finish (
          child_matches, child_matches ? "degenerate-io" : "degenerate-io-opposite-verdict")};
    }

    return std::nullopt;
  }

  std::optional<bool> try_syntactic_bypass (
      [[maybe_unused]] const spot::formula& spot_formula,
      [[maybe_unused]] const std::vector<std::string>& input_aps,
      [[maybe_unused]] const std::vector<std::string>& output_aps,
      [[maybe_unused]] std::optional<UNREAL_X_T> check_unreal,
      [[maybe_unused]] const std::optional<std::string>& synth_fname) {
#if ACACIA_FORCED_OUTPUT_CONTRADICTION
    if (not synth_fname.has_value ()) {
      acacia::forced_output_contradiction::result contradiction;
      {
        ACACIA_DIAG_SCOPED_TIMER (forced_contradiction_ms);
        contradiction =
            acacia::forced_output_contradiction::try_direct (spot_formula, input_aps, output_aps);
      }
# if ACACIA_ENABLE_DIAGNOSTICS
      if (auto* diag = acacia::diagnostics::current ()) {
        diag->forced_contradiction = contradiction.unrealizable ? "match" : "decline";
        diag->forced_contradiction_invariants = contradiction.invariants_seen;
        diag->forced_contradiction_responses = contradiction.responses_seen;
      }
# endif
      if (contradiction.unrealizable) {
        assert (contradiction.proof.has_value ());
        const auto& proof = *contradiction.proof;
        const char* witness_kind = "";
        switch (proof.kind) {
          case acacia::forced_output_contradiction::response_kind::fixed_delay:
            witness_kind = "fixed_delay";
            break;
          case acacia::forced_output_contradiction::response_kind::eventual:
            witness_kind = "eventual";
            break;
          case acacia::forced_output_contradiction::response_kind::contradictory_invariants:
            witness_kind = "contradictory_invariants";
            break;
        }
# if ACACIA_ENABLE_DIAGNOSTICS
        if (auto* diag = acacia::diagnostics::current ()) {
          diag->forced_contradiction_kind = witness_kind;
          diag->forced_contradiction_delay = proof.delay;
        }
# endif
        const bool child_matches = acacia::syntactic_bypass::matches_worker (
            acacia::syntactic_bypass::verdict::unrealizable, check_unreal.has_value ());
        verb_do (1, vout << "Forced-output contradiction found " << witness_kind << " witness\n");
        return std::optional<bool> {acacia::diagnostics::finish (
            child_matches,
            child_matches ? "forced-contradiction" : "forced-contradiction-opposite-verdict")};
      }
    }
#elif ACACIA_ENABLE_DIAGNOSTICS
    if (auto* diag = acacia::diagnostics::current ())
      diag->forced_contradiction = "off";
#endif

    // Spot's direct-strategy check is defined in the original Mealy frame, so
    // it must run before the unreal children swap inputs and outputs.  It
    // returns a formula verdict; map that verdict to the role of this child so
    // only the matching child reports a definitive answer to the parent.
    if (not synth_fname.has_value ()) {
      acacia::syntactic_bypass::result direct;
      {
        ACACIA_DIAG_SCOPED_TIMER (syntactic_bypass_ms);
        direct = acacia::syntactic_bypass::try_direct (spot_formula, output_aps);
      }
# if ACACIA_ENABLE_DIAGNOSTICS
      if (auto* diag = acacia::diagnostics::current ())
        diag->syntactic_bypass = acacia::syntactic_bypass::name (direct.value);
# endif
      if (direct.value != acacia::syntactic_bypass::verdict::unknown) {
        const bool child_matches =
            acacia::syntactic_bypass::matches_worker (direct.value, check_unreal.has_value ());
        verb_do (1, vout << "Syntactic bypass found formula "
                         << acacia::syntactic_bypass::name (direct.value) << '\n');
        return std::optional<bool> {acacia::diagnostics::finish (
            child_matches,
            child_matches ? "syntactic-bypass" : "syntactic-bypass-opposite-verdict")};
      }
    }
    return std::nullopt;
  }

  bool solve_decomposed (const spot::formula& spot_formula,
                         const std::vector<std::string>& input_aps,
                         const std::vector<std::string>& output_aps,
                         std::optional<UNREAL_X_T> check_unreal,
                         const std::optional<std::string>& synth_fname, run_one_ltl& runner) {
    if (check_unreal.has_value () and synth_fname.has_value ()) {
      if (runner (spot_formula))
        return acacia::diagnostics::finish (true, "monolithic-unreal-synthesis");
      return acacia::diagnostics::finish (false, "monolithic-unreal-synthesis");
    }

    // We are up for decomposition, so first we need to split the formula.
    // NOTE: we may have flipped inputs and outputs already, so we need to
    // provide inputs to the split function in that case.
    std::vector<std::vector<std::string>> out_part;
    acacia::legacy_phase decomposing ("decomposition");
    const auto part = acacia::literal_ap_partition (
        spot_formula, check_unreal.has_value () ? input_aps : output_aps, spot::ap_class::Output);
    auto [forms, outs] = spot::split_independent_formulas (spot_formula, part);
    if (auto* w = acacia::active_worker_record (); w && acacia::phase_records_enabled ()) {
      w->subjobs = std::max (size_t {1}, forms.size ());
      w->subjobs_executed = 0;
      w->subjob = 0;
    }
    acacia::legacy_count ("subjobs_planned", std::max (size_t {1}, forms.size ()));
    decomposing.finish ();
    acacia::diagnostics::snapshot ("after-decomposition");
    verb_do (2, vout << "Decomposed the input into " << forms.size () << " subformulas\n");

    if (forms.size () > 1 and
        not check_unreal.has_value () and not synth_fname.has_value ()) {
      bool any_component_simplified = false;
      size_t ordinal = 0;
      for (auto& sub_formula : forms) {
        if (auto* w = acacia::active_worker_record (); w && acacia::phase_records_enabled ())
          w->subjob = ++ordinal;
        const bool component_simplified =
            acacia::realizability::apply_simplifier (sub_formula, input_aps);
        any_component_simplified = any_component_simplified or component_simplified;
      }
# if ACACIA_ENABLE_DIAGNOSTICS
      if (auto* diag = acacia::diagnostics::current ())
        diag->rsimp_changed = diag->rsimp_changed or any_component_simplified;
# endif
      if (auto* w = acacia::active_worker_record (); w && acacia::phase_records_enabled ())
        w->subjob = 0;
      acacia::diagnostics::snapshot ("after-decomposition-rsimp");
      verb_do (2, vout << "Simplified decomposed subformulas: "
                       << (any_component_simplified ? "changed" : "unchanged") << std::endl);
    }

    for (size_t i = 0; i < forms.size (); ++i) {
      verb_do (2, vout << "Subformula " << i + 1 << ": " << forms[i] << std::endl);
      verb_do (2, vout << "with output set: ");
      std::vector<std::string> temp;
      for (auto& sf : outs[i]) {
        verb_do (2, vout << sf << " ");
        temp.push_back (sf.ap_name ());
      }
      out_part.emplace_back (std::move (temp));
      verb_do (2, vout << "\n");
    }

    bool result;
    if (forms.size () <= 1) {
      result = runner (spot_formula);
    }
    else {
      if (not check_unreal.has_value ())
        result = std::ranges::all_of (forms.begin (), forms.end (), std::ref (runner));
      else {
        auto assumptions = spot_formula.is (spot::op::Implies) ? spot_formula[0] : nullptr;
        bool output_assumptions = false;
        if (assumptions)
          assumptions.traverse ([&] (spot::formula f) {
            if (f.is (spot::op::ap) && part.is_output (f))
              output_assumptions = true;
            return output_assumptions;
          });

        // Spot can drop antecedent conjuncts when splitting a root implication
        // with output assumptions. Require the full antecedent in that case.
        result = std::ranges::any_of (forms, [&] (const spot::formula& component) {
          return (!output_assumptions ||
                  (component.is (spot::op::Implies) && component[0] == assumptions)) &&
                 runner (component);
        });
      }
      verb_do (3, vout << "Result of sub-calls to runner " << result << std::endl);
    }

    {
      if (auto* w = acacia::active_worker_record (); w && acacia::phase_records_enabled ()) {
        w->subjob = 0;
        w->k = -1;
      }
      acacia::legacy_phase accounting ("subjob-summary");
      if (auto* w = acacia::active_worker_record ())
        acacia::legacy_count ("subjobs_executed", w->subjobs_executed);
    }
    if (result) {
      if (synth_fname.has_value () && !check_unreal)
        runner.synthesis (spot_formula, out_part);
      return acacia::diagnostics::finish (true, "decomposition");
    }
    else {
      return acacia::diagnostics::finish (false, "decomposition");
    }
  }

}  // namespace

void validate_ltl_partition (const std::vector<std::string>& input_aps,
                            const std::vector<std::string>& output_aps) {
  const auto validate = [] (const std::vector<std::string>& declared, const char* kind) {
    for (const std::string& ap : declared)
      if (ap == ".inputs" or ap == ".outputs")
        error (EXIT_CODE_ERROR,
               "Error: %s value '%s' is a partition marker, not an atomic proposition.\n", kind,
               ap.c_str ());
  };
  validate (input_aps, "input");
  validate (output_aps, "output");
}

bool run_ltl (std::vector<std::string> input_aps, std::vector<std::string> output_aps,
              VECTOR_ELT_T opt_k, VECTOR_ELT_T opt_kmin, VECTOR_ELT_T opt_kinc,
              spot::formula spot_formula, const std::string& source_text,
              std::optional<UNREAL_X_T> check_unreal, TRANSLATION_PREF_T translation_pref,
              spot::postprocessor::optimization_level translation_effort, SPOT_FAST_T spot_fast,
              acacia::game_backend backend, const std::optional<std::string>& synth_fname,
              const specification_metadata& metadata, acacia::automaton_provider provider,
              acacia::candidate_mode candidate, bool equivariance, uint64_t diagnostic_deadline_ns,
              const std::string& diagnostic_source_sha256, weakening_mode weakening,
              acacia::obligation::control* obligation_eligibility, std::size_t worker_count,
              bool restriction_prepass, const std::string& aiger_mode) {
  acacia::synthesis::validate_aiger_mode (aiger_mode);
  // Protect internal callers as well as the CLI synthesis route.
  if (synth_fname.has_value ()) {
    backend = acacia::synthesis_backend (backend, true);
    provider = acacia::synthesis_provider (provider, true);
  }
  if (provider == acacia::automaton_provider::closure_recurrence &&
      !((!check_unreal && backend == acacia::game_backend::backward &&
         translation_pref == spot::postprocessor::Small) ||
        (backend == acacia::game_backend::spot_guarded_sparse &&
         (!check_unreal || *check_unreal == UNREAL_X_FORMULA))))
    std::abort ();
  if (provider != acacia::automaton_provider::frozen_graph &&
      provider != acacia::automaton_provider::closure_recurrence and
      ((check_unreal && *check_unreal != UNREAL_X_FORMULA) or
       backend != (acacia::is_closure_provider (provider)
                       ? acacia::game_backend::spot_guarded_sparse
                       : acacia::game_backend::spot_guarded)))
    std::abort ();
#if !ACACIA_SPOT_LAZY_PROVIDER
  if (provider == acacia::automaton_provider::spot_lazy ||
      provider == acacia::automaton_provider::spot_eager)
    std::abort ();
#endif
  controller_conversion conversion = controller_conversion::none;
  if (metadata.source_format == "tlsf" and metadata.tlsf_target == "Moore") {
    // Moore-to-Mealy lowering shifts inputs with X.  The first Mealy round
    // therefore reads a dummy input: retain its output, but start the emitted
    // circuit in its successor state before reading the first real input.
    conversion = metadata.tlsf_semantics.find ("Moore") != std::string::npos
                     ? controller_conversion::undo_input_shift
                     : controller_conversion::delay_outputs;
  }
  const auto families = metadata.tlsf_indexed_families ();
  std::vector<symmetry::indexed_family_hint> indexed_family_hints (families.begin (), families.end ());
  if (check_unreal.has_value ())
    for (auto& hint : indexed_family_hints)
      hint.is_input = not hint.is_input;
  acacia::diagnostics::scoped_child diag_scope (child_path (check_unreal));
  acacia::diagnostics::set_support_backend (acacia::game_backend_name (backend));
#if ACACIA_ENABLE_DIAGNOSTICS
  if (auto* diag = acacia::diagnostics::current ()) {
    diag->automaton_provider = acacia::automaton_provider_name (provider);
    diag->game_backend = acacia::game_backend_name (backend);
    diag->candidate_mode = acacia::candidate_mode_name (candidate);
    diag->translation_pref = translation_pref_name (translation_pref);
    diag->translation_effort = translation_effort_name (translation_effort);
    diag->source_format = metadata.source_format;
    diag->tlsf_semantics = metadata.tlsf_semantics;
    diag->tlsf_target = metadata.tlsf_target;
    diag->tlsf_effective_target = metadata.tlsf_effective_target;
    diag->tlsf_gr_level = metadata.tlsf_gr_level;
  }
#endif

  const bool restrictions = restriction_prepass && !synth_fname &&
                            metadata.source_format == "tlsf" &&
                            metadata.tlsf_effective_target == "Mealy" &&
                            metadata.tlsf_semantics.find ("Finite") == std::string::npos &&
                            (!check_unreal || *check_unreal == UNREAL_X_FORMULA);
  spot::formula restriction_objective = restrictions ? spot_formula : nullptr;
  acacia::unreal_witnesses::records weakening_records;
  weakening_records.bind_source (source_text, input_aps, output_aps);
  weakening_records.event ("weakening_requested_mode", weakening == weakening_mode::off
                                                           ? "\"mode\":\"off\""
                                                           : "\"mode\":\"basic\"");
  const auto try_restrictions = [&] {
    const auto solve = [&] (spot::formula restricted) {
      const bool proof =
          run_ltl (input_aps, output_aps, opt_k, opt_kmin, opt_kinc, restricted,
                   weakening_records ? spot::str_psl (restricted) : "", check_unreal,
                   translation_pref, translation_effort, spot_fast, backend, std::nullopt,
                   metadata, provider, candidate, false, diagnostic_deadline_ns,
                   diagnostic_source_sha256, weakening_mode::off, nullptr, 1);
      return proof ? (check_unreal ? EXIT_CODE_UNREAL : EXIT_CODE_REAL) : EXIT_CODE_UNKNOWN;
    };
    const bool proof = acacia::restriction::try_prepass (
        restriction_objective, metadata, input_aps, output_aps, check_unreal.has_value (),
        diagnostic_deadline_ns, solve);
    restriction_objective = nullptr;
    if (!proof)
      acacia::worker_route (check_unreal ? "unreal_formula" : "real",
                            acacia::game_backend_name (backend), "REAL");
    return proof;
  };
  // Fork before inheriting full-objective BDD preparation, except for the eligibility source.
  if (restrictions && !obligation_eligibility && try_restrictions ())
    return acacia::diagnostics::finish (true, "one-sided-restriction");
  const size_t original_inputs = input_aps.size (), original_outputs = output_aps.size ();
  bool rsimp_changed = false;

  // Realizability-preserving simplification (spot::realizability_simplifier):
  // force/remove input APs whose value cannot affect the verdict (e.g.
  // single-polarity APs), shrinking the automaton before translation --
  // measured ~880x on bounded-response specs with long X-chains.  Applied
  // ONCE here, on the original spec in the standard (Mealy) frame, BEFORE the
  // input/output swap below, so every forked child (real + both unreal
  // strategies) inherits the smaller formula.  This is sound by determinacy:
  // the simplifier preserves realizability of phi, and "phi realizable" <=>
  // "phi not unrealizable", so it equally preserves the unrealizability
  // verdict the unreal children compute.  Mirrors ltlsynt's up-front use of
  // the class; the decomposition branch below also mirrors ltlsynt's
  // component-local pass for real, decision-only children.  Skipped when
  // synthesizing a controller (-s): the removed APs would need
  // patch_mealy/patch_game on the emitted strategy, which is not wired up here.
  if (not synth_fname.has_value ()) {
    const bool formula_simplified =
        acacia::realizability::apply_simplifier (spot_formula, input_aps);
    rsimp_changed = formula_simplified;
#if ACACIA_ENABLE_DIAGNOSTICS
    if (auto* diag = acacia::diagnostics::current ())
      diag->rsimp_changed = formula_simplified;
#endif
    acacia::diagnostics::snapshot ("after-rsimp");
    verb_do (2, vout << "Simplified formula: " << spot_formula << std::endl);
  }

  // Publish from an existing arm at the common original-game boundary. The
  // parent has already started its other arms; it does no serial preprocessing.
  if (obligation_eligibility)
    acacia::obligation::publish_eligibility (obligation_eligibility, spot_formula);

  // Keep the helper's ordinary eligibility notification ahead of this arm's optional work.
  if (restrictions && obligation_eligibility && try_restrictions ())
    return acacia::diagnostics::finish (true, "one-sided-restriction");

  // closure-recurrence in fallback mode may use Spot anyway, so it keeps the
  // cheap Spot checks that decide many inputs before any construction.
  if (!acacia::is_closure_provider (provider) &&
      (provider != acacia::automaton_provider::closure_recurrence ||
       candidate == acacia::candidate_mode::fallback)) {
    acacia::legacy_phase bypass ("direct-checks");
    if (auto answer = try_degenerate_io (input_aps, output_aps, spot_formula, check_unreal,
                                         translation_pref, translation_effort, synth_fname,
                                         conversion);
        answer.has_value ())
      return *answer;

    if (auto answer =
            try_syntactic_bypass (spot_formula, input_aps, output_aps, check_unreal, synth_fname);
        answer.has_value ())
      return *answer;
  }

  if (check_unreal.has_value ()) {
    // We only check one thing at a time.
    assert (*check_unreal != UNREAL_X_BOTH);

    // Swap I and O.
    verb_do (2, vout << "Swapping inputs and outputs to check unrealizability\n");
    input_aps.swap (output_aps);
    verb_do (3, {
      auto print_aps = [] (const char* label, const auto& aps) {
        vout << label << "[";
        for (size_t i = 0; i < aps.size (); ++i)
          vout << (i ? ", " : "") << aps[i];
        vout << "]" << std::endl;
      };
      print_aps ("Inputs: ", input_aps);
      print_aps ("Outputs: ", output_aps);
    });
  }

  // We keep a bdd_dict at this level so that we can do synthesis later if
  // needed. We want BDDs for APs to be consistent through subformula/automata.
  spot::bdd_dict_ptr dict = spot::make_bdd_dict ();
  if constexpr (ACACIA_BDD_MAX_INCREASE > 0)
    acacia::configure_bdd ();

#if ACACIA_SPOT_GUARDED_BACKEND
  // bdd_init installs its own hook. Install ours after manager initialization
  // and before guarded-worker setup; the parent treats exit 2 as inconclusive.
  std::optional<acacia::spot_letters::BuddyErrors> guarded_bdd_errors;
  if (acacia::is_guarded_backend (backend))
    guarded_bdd_errors.emplace ();
#endif

  // Create BDDs for the input and output APs, and associate them with the
  // runner that we will use for the transformation and (un)real check.
  run_one_ltl runner (
      dict, input_aps, output_aps, opt_k, opt_kmin, opt_kinc, check_unreal, translation_pref,
      translation_effort, spot_fast, backend, provider, candidate, worker_count, equivariance,
      synth_fname, aiger_mode, conversion, indexed_family_hints,
      metadata.source_format + ";semantics=" + metadata.tlsf_semantics +
          ";target=" + metadata.tlsf_target + ";effective=" +
          ((metadata.tlsf_effective_target.empty () || metadata.tlsf_effective_target == "-")
               ? "Mealy"
               : metadata.tlsf_effective_target) +
          (check_unreal ? ";polarity=unreal-formula" : ";polarity=real"),
      weakening_records);

  acacia::legacy_phase prepass ("pre-pass");
  weakening_records.enter (
      spot_formula, diagnostic_deadline_ns, diagnostic_source_sha256,
      metadata.source_format.c_str (), metadata.tlsf_semantics.c_str (),
      metadata.tlsf_target.c_str (),
      (metadata.tlsf_effective_target.empty () || metadata.tlsf_effective_target == "-")
          ? "Mealy"
          : metadata.tlsf_effective_target.c_str (),
      rsimp_changed, original_inputs, original_outputs,
      weakening == weakening_mode::off ? "off" : "basic");
  std::optional<bool> weakened_answer;
  // Invariant: shipped defaults select basic; only explicit extended mode used
  // the retired planner/receipts. Basic and off retain their loop and fallback.
  if (weakening == weakening_mode::off) {
    weakening_records.eligibility ("disabled", 0, 0, 0, 0, 0);
    weakening_records.finish ("ineligible");
  }
  else
    weakened_answer = acacia::unreal_witnesses::try_safety_core_witnesses (
        spot_formula, check_unreal.has_value (), synth_fname.has_value (), runner,
        weakening_records);
  if (auto* w = acacia::active_worker_record ())
    acacia::legacy_count ("subjobs_executed", w->subjobs_executed);
  prepass.finish ();
  if (auto* w = acacia::active_worker_record (); w && acacia::phase_records_enabled ()) {
    w->subjob = 0;
    w->k = -1;
    w->subjobs = 1;
    w->subjobs_executed = 0;
  }
  if (weakened_answer.has_value ()) {
    acacia::diagnostics::set_final_reason ("unreal-safety-core-witness");
    return acacia::diagnostics::finish (*weakened_answer, "unreal-safety-core-witness");
  }

  weakening_records.fallback (spot_formula);

  return solve_decomposed (spot_formula, input_aps, output_aps, check_unreal, synth_fname, runner);
}
