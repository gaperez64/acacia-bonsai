#include "tests/tlsf_parenthesized.hh"
#include "tlsf_frontend.hh"
#include "tlsf_spot.hh"
#include <unordered_set>

#include <algorithm>
#include <array>
#include <chrono>
#include <filesystem>
#include <iomanip>
#include <iostream>

namespace {
  namespace fs = std::filesystem;
  using clock_type = std::chrono::steady_clock;

  size_t distinct_nodes (const TlsfAstNode* root) {
    std::unordered_set<const TlsfAstNode*> seen;
    std::vector<const TlsfAstNode*> pending {root};
    while (!pending.empty ()) {
      const auto* node = pending.back ();
      pending.pop_back ();
      if (seen.insert (node).second)
        for (unsigned i = 0; i < tlsf_ast_node_child_count (node); ++i)
          pending.push_back (tlsf_ast_node_child (node, i));
    }
    return seen.size ();
  }

  double time_us (auto build) {
    const auto start = clock_type::now ();
    const auto formula = build ();
    return std::chrono::duration<double, std::micro> (clock_type::now () - start).count ();
  }

  void measure (const TlsfAst* ast, const fs::path& path) {
    const auto* root = tlsf_ast_root (ast);
    std::array<double, 5> old_times, new_times;
    size_t bytes;
    // Time the same unquoted print-and-parse path used in the original benchmark.
    const auto old_path = [&] {
      return parse_printed_objective (reinterpret_cast<const Node*> (root), false, &bytes);
    };
    const auto new_path = [&] { return acacia::tlsf_frontend::from_ast (root); };
    // Alternate order. Each timed result releases its Spot nodes before the next build.
    for (size_t i = 0; i < old_times.size (); ++i) {
      if (i % 2 == 0) {
        old_times[i] = time_us (old_path);
        new_times[i] = time_us (new_path);
      }
      else {
        new_times[i] = time_us (new_path);
        old_times[i] = time_us (old_path);
      }
    }
    std::ranges::sort (old_times);
    std::ranges::sort (new_times);
    std::cout << path.generic_string () << '\t' << distinct_nodes (root) << '\t' << bytes << '\t'
              << old_times[2] << '\t' << new_times[2] << '\n';
  }
}

int main (int argc, char** argv) try {
  const bool timing = argc > 1 && std::string_view (argv[1]) == "--time";
  if (argc < (timing ? 3 : 2)) {
    std::cerr << "usage: tlsf-spot-compare [--time] DIRECTORY...\n";
    return 2;
  }
  if (timing)
    std::cout << "spec\tdistinct_ast_nodes\tprinted_bytes\told_median_us\tnew_median_us\n"
              << std::fixed << std::setprecision (3);
  size_t total = 0, matched = 0;
  for (int i = timing ? 2 : 1; i < argc; ++i) {
    const fs::path dir = argv[i];
    std::vector<fs::path> paths;
    for (const auto& entry : fs::recursive_directory_iterator (dir))
      if (entry.is_regular_file () && entry.path ().extension () == ".tlsf")
        paths.push_back (entry.path ());
    if (paths.empty ()) {
      std::cerr << "no .tlsf files under " << dir << '\n';
      return 1;
    }
    std::ranges::sort (paths);
    total += paths.size ();
    for (const auto& path : paths) {
      try {
        auto spec = acacia::tlsf_frontend::load (path);
        if (spec.formula != parse_parenthesized (spec.ast.get ()))
          throw std::runtime_error ("different Spot formulas");
        if (timing) {
          spec.formula = nullptr;
          measure (spec.ast.get (), path.lexically_relative (dir));
        }
        ++matched;
      } catch (const std::exception& e) {
        std::cerr << path << ": " << e.what () << '\n';
      }
    }
  }
  std::cerr << matched << " of " << total << " TLSF objectives matched\n";
  return total == matched ? 0 : 1;
} catch (const std::exception& e) {
  std::cerr << e.what () << '\n';
  return 2;
}
