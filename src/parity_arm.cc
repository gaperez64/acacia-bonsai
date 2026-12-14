#include "parity_arm.hh"

#include "phase_records.hh"
#include "solver/accounting_identity.hh"
#include "solver/controller_writer.hh"
#include "solver/mealy_to_moore.hh"
#include "solver/obligation_helper.hh"
#include "solver/parity/route.hh"
#include "solver/parity/tlsf_dpa.hh"
#include "solver/synthesis_rendezvous.hh"

#include <algorithm>
#include <optional>
#include <spot/tl/parse.hh>
#include <stdexcept>

namespace acacia {
  namespace {
    struct dpa_stopped {
        TlsfDpaStatus status;
    };
    void record (const char* arm, const char* event, unsigned tier) {
      if (!phase_records_enabled ())
        return;
      auto* worker = active_worker_record ();
      if (!worker)
        return;
      char line[768];
      const int length =
          snprintf (line, sizeof line,
                    "{\"arm\":\"%s\",\"event\":\"%s\",\"worker\":%u,"
                    "\"worker_pid\":%ld,\"seq\":%llu,\"tier\":%u,"
                    "\"mono_ns\":%llu,\"trust\":\"exact_game\",\"same_library_checked\":false,"
                    "\"independent_checked\":false}\n",
                    arm, event, worker->index, long (worker->pid), ++worker->sequence, tier,
                    (unsigned long long) phase_clock (CLOCK_MONOTONIC));
      if (length > 0 && size_t (length) < sizeof line)
        phase_records_send (line, size_t (length));
      else
        phase_records_drop ();
    }
  }

  void parity_arm_exhausted (worker_record& record) {
    auto* previous = active_worker_record ();
    active_worker_record () = &record;
    worker_stopped ("rss_share");
    active_worker_record () = previous;
  }

  int run_parity_arm (const arg_parse_result& args, const portfolio_arm& selection,
                      uint64_t deadline_mono_ns, uint64_t rss_share) {
    const bool oxidd = selection.parity_oxidd;
    const char* arm = selection.native_name ();
    worker_route ("original_game", "parity", "unknown");
    worker_stage ("parity_preprocessing");
    const char* stage = "preprocessing";
    try {
      if (!obligation::limit_address_space ()) {
        worker_stopped ("address_space_limit");
        return EXIT_CODE_UNKNOWN;
      }
      tlsf_frontend::specification child_local;
      const auto& objective = args.prepare_objective (child_local);
      const auto& metadata = objective.metadata;
      validate_ltl_partition (objective.inputs, objective.outputs);
      if (oxidd && !objective.ast) {
        worker_decline ("dpa_missing_ast");
        return EXIT_CODE_UNKNOWN;
      }
      // TLSF is already in its effective Mealy frame.
      parity_route::request input;
      input.formula = objective.formula;
      if (!args.tlsf_specified) {
        const auto parsed = spot::parse_infix_psl (args.ltl_text);
        if (!parsed.f || !parsed.errors.empty ()) {
          worker_stopped ("invalid_formula");
          return EXIT_CODE_UNKNOWN;
        }
        input.formula = parsed.f;
      }
      input.inputs = objective.inputs;
      input.outputs = objective.outputs;
      if (phase_records_enabled ())
        accounting_identity (input.formula, input.inputs, input.outputs,
                             oxidd ? "oxidd-parity" : "spot-parity",
                             oxidd ? "tlsf-dpa-stage1:max-odd:bounded-bfs"
                                   : "Generic:Deterministic:High:simul=0:ba-simul=0:det-simul=0:"
                                     "tls-impl=1:wdba-minimize=2",
                             "parity-route");
      parity_route::options config;
      config.synthesis = args.synth_fname.has_value ();
      config.aiger_mode = args.aiger_mode;
      config.reduction = args.parity_mealy_reduction;
      config.deadline_mono_ns = deadline_mono_ns;
      config.worker_rss_share = rss_share;
      if (metadata.tlsf_target == "Moore")
        config.adapt_circuit = [undo = metadata.tlsf_semantics.find ("Moore") !=
                                       std::string::npos] (spot::aig_ptr circuit) {
          return synthesis::mealy_to_moore (circuit, undo);
        };
      unsigned tier = 0;
      config.on_classified = [&] (unsigned value, const std::string&) {
        tier = value;
        worker_route (oxidd       ? "tlsf_dpa"
                      : value < 4 ? "deterministic_buchi"
                                  : "acd_parity",
                      oxidd       ? "oxidd"
                      : value < 4 ? "spot-fast"
                                  : "spot",
                      "unknown");
        record (arm, "parity_tier", tier);
      };
      config.on_solved = [&] { record (arm, "parity_solved", tier); };
      config.on_verdict = [&] (bool real) {
        if (auto* worker = active_worker_record ())
          worker_record_text (worker->proof_polarity, real ? "REAL" : "UNREAL");
        record (arm, "parity_verdict", tier);
        if (args.synth_fname)
          synthesis::await_selection (real ? EXIT_CODE_REAL : EXIT_CODE_UNREAL);
      };
      if (oxidd) {
        tlsf_dpa::limits budget;
        // Share one 120-second construction/import deadline with the worker.
        constexpr uint64_t construction_ns = 120ULL * 1000000000ULL;
        const auto deadline = phase_clock (CLOCK_MONOTONIC) + construction_ns;
        budget.construction.deadline_mono_ns =
            deadline_mono_ns ? std::min (deadline, deadline_mono_ns) : deadline;
        config.deadline_mono_ns = budget.construction.deadline_mono_ns;
        size_t workers = args.ordinary_budget_slots ();
        // Count shares the scoped RSS guard without consuming a construction share.
        if (args.arms && args.parity_memory_share == obligation::memory_share::headroom &&
            obligation::scope_memory ("memory.max"))
          workers -= args.budget_slots
                         ? args.budget_count
                         : std::ranges::count (*args.arms, portfolio_arm_kind::symcount,
                                               &portfolio_arm::kind);
        const auto share = obligation::rss_share (workers);
        // Reserve 1/8 for solving; the worker RSS cap covers overlapping C/BDD/import storage.
        budget.construction.max_host_bytes = budget.import_bytes =
            std::max<uint64_t> (1, share - share / 8);
        // Allow 128 bytes per node for nodes, unique tables and a 1:4 apply cache.
        budget.construction.bdd_nodes = std::clamp<uint64_t> (share / 128, 256, 1u << 30);
        budget.construction.bdd_cache = budget.construction.bdd_nodes / 4;
        // These calls are cooperatively bounded only between opaque Spot stages.
        // Parent deadline and process AS/RSS remain the hard boundary inside them.
        config.check = [budget] {
          const auto status = tlsf_dpa::check_budget (budget);
          if (status.code != TLSF_DPA_OK)
            throw dpa_stopped {status};
        };
        TlsfDpaStatus status;
        auto context = tlsf_dpa::context (nullptr, tlsf_dpa_free);
        {
          stage = "dpa_create";
          legacy_phase construction (stage);
          legacy_count ("max_host_bytes", budget.construction.max_host_bytes);
          legacy_count ("max_import_bytes", budget.import_bytes);
          legacy_count ("max_bdd_nodes", budget.construction.bdd_nodes);
          test_budget_metric ("construction_deadline_mono_ns",
                              budget.construction.deadline_mono_ns);
          const auto construct = [&] {
            return tlsf_dpa::create (tlsf_ast_root (objective.ast.get ()), input.inputs,
                                     input.outputs, budget, status);
          };
          context = construct ();
          if (status.code == TLSF_DPA_DECLINED && status.reason == TLSF_DPA_UNSUPPORTED) {
            // Preserve the explicit existing general-admission trust assumption.
            budget.construction.allow_unproved = true;
            context = construct ();
          }
        }
        tlsf_dpa::result imported;
        imported.status = status;
        if (context && status.code == TLSF_DPA_OK) {
          stage = "dpa_expand_import";
          legacy_phase expansion (stage);
          std::optional<legacy_phase> import_phase;
          std::function<void (const char*, double)> observe;
          if (phase_records_enabled ())
            observe = [&] (const char* name, double seconds) {
              if (seconds < 0)
                import_phase.emplace (name);
              else
                import_phase.reset ();
            };
          imported = tlsf_dpa::import (*context, budget, spot::make_bdd_dict (), observe);
        }
        if (phase_records_enabled ()) {
          char line[768];
          const int length =
              snprintf (line, sizeof line,
                        "{\"arm\":\"%s\",\"event\":\"dpa_import\",\"stage\":\"%s\","
                        "\"states\":%zu,\"imported_states\":%zu,\"edges\":%zu,\"labels\":%zu,"
                        "\"import_bytes\":%zu,\"reason\":\"%s\"}\n",
                        arm, imported.stage, context ? tlsf_dpa_state_count (context.get ()) : 0,
                        imported.states.size (), imported.edges, imported.labels,
                        imported.import_bytes, tlsf_dpa::reason (imported.status));
          if (length > 0 && size_t (length) < sizeof line)
            phase_records_send (line, size_t (length));
        }
        if (!imported.automaton) {
          if (imported.status.reason == TLSF_DPA_UNSUPPORTED)
            worker_decline (tlsf_dpa::reason (imported.status));
          else
            worker_stopped (tlsf_dpa::reason (imported.status));
          return EXIT_CODE_UNKNOWN;
        }
        input.automaton = std::move (imported.automaton);
        input.frame = parity_route::timing_frame::effective_mealy;
      }
      std::optional<legacy_phase> phase;
      const auto solve = oxidd ? parity_route::run_positive_dpa : parity_route::run;
      auto answer = solve (input, config, [&] (const char* name, const auto&, double s) {
        stage = name;
        if (s < 0)
          phase.emplace (name);
        else
          phase.reset ();
      });
      if (answer.verdict != "REALIZABLE" && answer.verdict != "UNREALIZABLE") {
        worker_stopped ("inconclusive");
        return EXIT_CODE_UNKNOWN;
      }
      const bool real = answer.verdict == "REALIZABLE";
      if (real && args.synth_fname) {
        legacy_phase export_phase ("parity_export");
        if (!(answer.reduced_aiger.empty ()
                  ? synthesis::write_controller (*args.synth_fname, answer.circuit)
                  : synthesis::write_controller (*args.synth_fname, answer.reduced_aiger))) {
          worker_stopped ("controller_export_failed");
          return EXIT_CODE_UNKNOWN;
        }
      }
      return real ? EXIT_CODE_REAL : EXIT_CODE_UNREAL;
    } catch (const dpa_stopped& failure) {
      worker_stopped (tlsf_dpa::reason (failure.status));
    } catch (const std::bad_alloc&) {
      if (std::strcmp (stage, "translate") == 0)
        worker_stopped ("translation_allocation");
      else
        worker_stopped ("allocation");
    } catch (const std::length_error&) {
      worker_stopped ("capacity");
    } catch (const std::exception& error) {
      const std::string message = error.what ();
      if (message.find ("too many acceptance sets") != std::string::npos ||
          message.find ("Too many acceptance sets") != std::string::npos ||
          message == "acceptance formula is too large")
        worker_decline ("acceptance_capacity");
      else
        worker_stopped ("parity_exception");
    } catch (...) {
      worker_stopped ("parity_exception");
    }
    return EXIT_CODE_UNKNOWN;
  }
}
