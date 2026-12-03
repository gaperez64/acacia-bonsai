#include "tlsf_frontend.hh"

#include "phase_records.hh"
#include "tlsf_spot.hh"

#include <fstream>
#include <sstream>
#include <stdexcept>
#include <utility>

namespace acacia::tlsf_frontend {

  namespace {
    void record_parse_call (bool captured) noexcept {
      if (!phase_records_enabled ())
        return;
      static pid_t owner = -1;
      static unsigned calls = 0;
      const auto pid = getpid ();
      if (owner != pid) {
        owner = pid;
        calls = 0;
      }
      const auto* worker = active_worker_record ();
      char line[256];
      const int length =
          snprintf (line, sizeof line,
                    "{\"event\":\"tlsf_parse\",\"pid\":%ld,\"role\":\"%s\",\"call\":%u,"
                    "\"captured\":%s,\"mono_ns\":%llu}\n",
                    long (pid), worker ? worker->requested_backend : "parent", ++calls,
                    captured ? "true" : "false",
                    (unsigned long long) phase_clock (CLOCK_MONOTONIC));
      if (length > 0 && size_t (length) < sizeof line)
        phase_records_send (line, size_t (length));
      else
        phase_records_drop ();
    }

    std::vector<symmetry::declared_family> declared_families (tlsf::Conversion& result) {
      std::vector<symmetry::declared_family> families;
      families.reserve (result.indexed_families.size ());
      for (auto& family : result.indexed_families)
        families.push_back ({not family.is_output, family.lo, family.hi,
                             std::move (family.members), symmetry::declared_family::kind::element});
      return families;
    }

  }  // namespace

  static specification make_specification (tlsf::Conversion& result,
                                           std::shared_ptr<const TlsfAst> ast,
                                           metadata_check check = nullptr) {
    specification value;
    value.metadata.source_format = "tlsf";
    value.metadata.tlsf_semantics = result.semantics;
    value.metadata.tlsf_target = result.original_target;
    value.metadata.tlsf_effective_target = result.effective_target;
    value.metadata.tlsf_gr_level = result.gr_level;
    value.metadata.tlsf_declared_families = declared_families (result);
    value.metadata.tlsf_has_indexed_conjunction = result.has_indexed_conjunction;

    value.metadata.tlsf_normalized_objective = std::move (result.preprocessed_ltl);
    if (value.metadata.tlsf_normalized_objective.empty ())
      throw std::runtime_error ("TLSF conversion produced an empty formula");
    if (check)
      check (value.metadata);
    value.ast = std::move (ast);
    value.formula = from_ast (tlsf_ast_root (value.ast.get ()));
    // Stable serialization convention only; TLSF does not define a total AP
    // order.  Scalars precede ordinary and enum buses, source declarations are
    // reversed within each group, and bus members retain ascending index order.
    // Indexed-family provenance uses the same member order.
    value.inputs = std::move (result.inputs);
    value.outputs = std::move (result.outputs);
    return value;
  }

  specification parse (std::string_view text, metadata_check check) {
    record_parse_call (false);
    // Keep source INFO while lowering directly to Acacia's Mealy frame.
    auto result = tlsf::convert (std::string {text}, "Mealy");
    return make_specification (result, std::move (result.ast), check);
  }

  specification parse_with_value_origins (std::string_view text) {
    record_parse_call (true);
    auto result = tlsf::convert_with_value_origins (std::string {text}, "Mealy");
    auto owner = std::make_shared<tlsf::CapturedAst> (std::move (result.ast));
    auto spec = make_specification (result.conversion, {owner, owner->get ()});
    spec.value_origins = owner->value_origins ();
    return spec;
  }

  static auto load_with (const std::string& path, auto convert) {
    std::ifstream input {path};
    if (not input)
      throw std::runtime_error ("unable to open TLSF file: " + path);
    std::ostringstream contents;
    contents << input.rdbuf ();
    try {
      return convert (contents.str ());
    } catch (const std::exception& error) {
      throw std::runtime_error ("unable to convert TLSF file " + path + ": " + error.what ());
    }
  }

  specification load (const std::string& path) {
    return load_with (path, [] (const auto& text) { return parse (text); });
  }

  specification load_with_value_origins (const std::string& path) {
    return load_with (path, parse_with_value_origins);
  }

}  // namespace acacia::tlsf_frontend
