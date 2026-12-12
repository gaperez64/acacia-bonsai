#pragma once

#include "phase_records.hh"
#include "solver/ap_partition.hh"
#include "solver/diagnostics.hh"

#include <spot/tl/apcollect.hh>
#include <spot/tl/formula.hh>
#include <string>
#include <vector>

namespace acacia::realizability {

  inline bool apply_simplifier (spot::formula& formula,
                                const std::vector<std::string>& input_aps) {
    acacia::legacy_phase simplifying ("simplification");
    spot::formula before_simplification = formula;
    {
#if ACACIA_ENABLE_DIAGNOSTICS
      auto* diag = acacia::diagnostics::current ();
      acacia::diagnostics::scoped_timer timer (diag ? &diag->rsimp_ms : nullptr);
#endif
      const auto part = literal_ap_partition (formula, input_aps, spot::ap_class::Input);
      spot::realizability_simplifier rsimp (formula, part);
      formula = rsimp.simplified_formula ();
    }
    return before_simplification != formula;
  }

}  // namespace acacia::realizability
