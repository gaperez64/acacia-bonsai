#pragma once
#include "arg_parser.hh"
#include <string_view>

#include <cstdint>
#include <stdexcept>
namespace acacia {
  struct count_width_exceeded : std::length_error {
      count_width_exceeded () : std::length_error ("index count exceeds uint16_t") {}
  };
  inline void check_count_width (const specification_metadata& metadata) {
    for (const auto& family : metadata.tlsf_indexed_families ())
      if (family.members.size () > UINT16_MAX)
        throw count_width_exceeded {};
  }

  inline const tlsf_frontend::specification& prepare_count_objective (
      const arg_parse_result& args, tlsf_frontend::specification& local,
      obligation::control* channel, auto publish_eligibility) {
    const auto& spec = args.prepare_objective (local, channel ? nullptr : check_count_width);
    if (channel) {
      // Publish eligibility before checking width so a symcount decline cannot
      // suppress the obligation arm.
      publish_eligibility (spec);
      check_count_width (spec.metadata);
    }
    return spec;
  }

  // both:symcount:spot (#454): the count-quotiented game of symmetric specs.
  int run_symcount_arm (const tlsf_frontend::specification& objective, std::string_view tlsf_source,
                        uint64_t deadline_mono_ns);
}
