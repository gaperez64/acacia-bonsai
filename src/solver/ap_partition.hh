#pragma once

#include <bddx.h>
#include <spot/tl/apclass.hh>
#include <string>
#include <vector>

namespace acacia {

  struct ap_partition {
      bdd inputs, outputs;
  };

  inline ap_partition project_ap_partition (const bdd& ap_vars, const bdd& all_inputs,
                                            const bdd& all_outputs) {
    // Project the opposite interface cube out of the automaton's AP cube.
    // Call after worker transformations, which may remove atomic propositions.
    return {bdd_exist (ap_vars, all_outputs), bdd_exist (ap_vars, all_inputs)};
  }

  // Classify literal names as side and all remaining APs in formula as the opposite side.
  // side must be Input or Output.
  inline spot::ap_partition literal_ap_partition (spot::formula formula,
                                                  const std::vector<std::string>& names,
                                                  spot::ap_class side) {
    spot::ap_partition part;
    for (const auto& name : names)
      part.set_class (spot::formula::ap (name), side);
    const auto other =
        side == spot::ap_class::Input ? spot::ap_class::Output : spot::ap_class::Input;
    formula.traverse ([&] (spot::formula ap) {
      if (ap.is (spot::op::ap) && part.class_of (ap) == spot::ap_class::Unknown)
        part.set_class (ap, other);
      return false;
    });
    return part;
  }

}  // namespace acacia
