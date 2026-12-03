#pragma once

#include "configuration.hh"
#include "solver/game_backend.hh"
#include "solver/spot_fast_mode.hh"
#include "solver/symmetry_certificate.hh"

#include <cstdint>
#include <optional>
#include <spot/twaalgos/postproc.hh>
#include <string>
#include <vector>

namespace acacia::obligation { struct control; }

// These are the valid ways of treating unrealizability.
enum class weakening_mode { basic, off };

enum UNREAL_X_T : char { UNREAL_X_FORMULA = 'f', UNREAL_X_AUTOMATON = 'a', UNREAL_X_BOTH };
using TRANSLATION_PREF_T = spot::postprocessor::output_pref;

struct specification_metadata {
    std::string source_format = "ltl";
    std::string tlsf_semantics = "-";
    std::string tlsf_target = "-";
    std::string tlsf_effective_target = "-";
    int tlsf_gr_level = -1;
    // Exact linked-frontend normalization, before any realizability simplification.
    std::string tlsf_normalized_objective;
    // Declaration provenance, independent of the symmetry detector's syntax gate.
    std::vector<symmetry::declared_family> tlsf_declared_families;
    bool tlsf_has_indexed_conjunction = false;

    std::span<const symmetry::declared_family> tlsf_indexed_families () const {
      return tlsf_has_indexed_conjunction ? std::span {tlsf_declared_families}
                                          : std::span<const symmetry::declared_family> {};
    }
};

inline const char* translation_pref_name (TRANSLATION_PREF_T preference) {
  switch (preference) {
    case spot::postprocessor::Any: return "any";
    case spot::postprocessor::Small: return "small";
    case spot::postprocessor::Deterministic: return "deterministic";
    default: return "unknown";
  }
}

inline const char* translation_effort_name (spot::postprocessor::optimization_level effort) {
  switch (effort) {
    case spot::postprocessor::High: return "high";
    case spot::postprocessor::Medium: return "medium";
    case spot::postprocessor::Low: return "low";
    default: return "unknown";
  }
}

void validate_ltl_partition (const std::vector<std::string>& input_aps,
                            const std::vector<std::string>& output_aps);

bool run_ltl (std::vector<std::string> input_aps, std::vector<std::string> output_aps,
              VECTOR_ELT_T opt_k, VECTOR_ELT_T opt_kmin, VECTOR_ELT_T opt_kinc,
              spot::formula spot_formula, const std::string& source_text,
              std::optional<UNREAL_X_T> check_unreal, TRANSLATION_PREF_T translation_pref,
              spot::postprocessor::optimization_level translation_effort, SPOT_FAST_T spot_fast,
              acacia::game_backend backend, const std::optional<std::string>& synth_fname,
              const specification_metadata& metadata = {},
              acacia::automaton_provider provider = acacia::automaton_provider::frozen_graph,
              acacia::candidate_mode candidate = acacia::candidate_mode::only,
              bool equivariance = true, uint64_t diagnostic_deadline_ns = 0,
              const std::string& diagnostic_source_sha256 = {},
              weakening_mode weakening = weakening_mode::basic,
              acacia::obligation::control* obligation_eligibility = nullptr,
              std::size_t worker_count = 1, bool restriction_prepass = false,
              const std::string& aiger_mode = "isop");
