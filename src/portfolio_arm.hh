#pragma once

#include "configuration.hh"
#include "solver/game_backend.hh"
#include "solver/solver_invoker.hh"
#include <string_view>

#include <algorithm>
#include <cctype>
#include <optional>
#include <string>
#include <vector>

enum class portfolio_arm_kind {
  legacy, gr1, gr1_lift, gr1_real_lift, param_lift, obligation, parity, symcount
};

struct legacy_arm_options {
    TRANSLATION_PREF_T translation_pref;
    UNREAL_X_T unreal_x;
    acacia::game_backend backend;
    acacia::automaton_provider provider = acacia::automaton_provider::frozen_graph;
    bool provider_explicit = false;
    spot::postprocessor::optimization_level translation_effort = spot::postprocessor::High;

    bool operator== (const legacy_arm_options& rhs) const {
      return translation_pref == rhs.translation_pref && unreal_x == rhs.unreal_x &&
             backend == rhs.backend && provider == rhs.provider;
    }
};

struct portfolio_arm {
    bool unreal;  // false selects a realizability arm
    bool both = false;  // exact arms may prove either side
    portfolio_arm_kind kind;
    bool parity_oxidd = false;
    std::optional<legacy_arm_options> legacy;

    portfolio_arm (bool is_unreal, TRANSLATION_PREF_T translation_pref, UNREAL_X_T unreal_x,
                   acacia::game_backend backend,
                   acacia::automaton_provider provider = acacia::automaton_provider::frozen_graph,
                   bool provider_explicit = false)
        : unreal (is_unreal), kind (portfolio_arm_kind::legacy),
          legacy (legacy_arm_options {translation_pref, unreal_x, backend,
                                      provider, provider_explicit}) {}

    static portfolio_arm native (bool is_unreal, portfolio_arm_kind native_kind,
                                 bool is_both = false) {
      return portfolio_arm (is_unreal, native_kind, is_both);
    }

    const char* native_name () const {
      if (kind == portfolio_arm_kind::parity) {
        return parity_oxidd ? "both:parity:oxidd" : "both:parity:spot";
      }
      if (kind == portfolio_arm_kind::obligation)
        return "both:obligation:spot";
      if (kind == portfolio_arm_kind::symcount)
        return "both:symcount:spot";
      if (kind == portfolio_arm_kind::gr1)
        return both ? "both:gr1:oxidd" : unreal ? "unreal:gr1:oxidd" : "real:gr1:oxidd";
      if (kind == portfolio_arm_kind::gr1_lift)
        return "both:gr1-lift:oxidd";
      if (kind == portfolio_arm_kind::gr1_real_lift)
        return "both:gr1-real-lift:oxidd";
      return "real:param-lift:oxidd";
    }

    bool operator== (const portfolio_arm& rhs) const {
      return kind == rhs.kind && parity_oxidd == rhs.parity_oxidd &&
             unreal == rhs.unreal && both == rhs.both && legacy == rhs.legacy;
    }

  private:
    portfolio_arm (bool is_unreal, portfolio_arm_kind native_kind, bool is_both)
        : unreal (is_unreal), both (is_both), kind (native_kind), legacy (std::nullopt) {}
};

inline const portfolio_arm* restriction_prepass_arm (const std::vector<portfolio_arm>& arms,
                                                     bool unreal) {
  const auto arm = std::ranges::find_if (arms, [=] (const auto& candidate) {
    return candidate.legacy && candidate.unreal == unreal &&
           (!unreal || candidate.legacy->unreal_x == UNREAL_X_FORMULA);
  });
  return arm == arms.end () ? nullptr : &*arm;
}

enum class portfolio_arm_parse_error {
  none,
  empty_list,
  empty_spec,
  malformed_spec,
  polarity,
  real_transform,
  unreal_transform,
  backend,
  provider,
  native_provider,
  native_transform,
  gr1_lift_polarity,
  both_transform,
  native_backend,
  obligation_spec,
  parity_spec,
  symcount_spec,
  duplicate,
};

struct portfolio_arm_parse_result {
    std::vector<portfolio_arm> arms;
    portfolio_arm_parse_error error = portfolio_arm_parse_error::none;
    std::string spec;
    std::string value;
};

portfolio_arm_parse_result parse_portfolio_arms (std::string_view arg);
