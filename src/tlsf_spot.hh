#pragma once

#include <memory_resource>
#include <tlsf/ast_api.h>
#include <unordered_map>
#include <unordered_set>

#include <span>
#include <spot/tl/formula.hh>
#include <stdexcept>
#include <vector>

namespace acacia::tlsf_frontend {

  // The encoded-family checker uses the same constructors with substituted children.
  inline spot::formula build_node (const TlsfAstNode* node, auto child,
                                   size_t* spot_operands = nullptr) {
    using F = spot::formula;
    const auto left = [&] { return child (0); };
    const auto right = [&] { return child (1); };
    const auto kind = tlsf_ast_node_kind (node);
    switch (kind) {
      case TLSF_AST_TRUE: return F::tt ();
      case TLSF_AST_FALSE: return F::ff ();
      case TLSF_AST_AP: return F::ap (tlsf_ast_node_ap_name (node));
      case TLSF_AST_NOT: return F::Not (left ());
      case TLSF_AST_AND:
      case TLSF_AST_OR: {
        auto lhs = left (), rhs = right ();
        // Spot merges same-kind child lists before checking equality.
        if (lhs == rhs)
          return lhs;
        if (spot_operands)
          *spot_operands += 2;
        return kind == TLSF_AST_AND ? F::And (std::move (lhs), std::move (rhs))
                                    : F::Or (std::move (lhs), std::move (rhs));
      }
      case TLSF_AST_IMPL: return F::Implies (left (), right ());
      case TLSF_AST_EQUIV: return F::Equiv (left (), right ());
      case TLSF_AST_X: return F::X (left ());
      case TLSF_AST_F: return F::F (left ());
      case TLSF_AST_G: return F::G (left ());
      case TLSF_AST_U: return F::U (left (), right ());
      case TLSF_AST_W: return F::W (left (), right ());
      case TLSF_AST_R: return F::R (left (), right ());
      case TLSF_AST_M: return F::M (left (), right ());
      case TLSF_AST_X_STRONG:
        throw std::runtime_error ("finite-only X[!] in infinite TLSF objective");
      case TLSF_AST_KIND_COUNT: break;
    }
    throw std::runtime_error ("unknown or unlowered TLSF AST node in infinite objective");
  }

  inline spot::formula build_batch (spot::op kind, std::span<spot::formula> operands,
                                    size_t* spot_operands = nullptr) {
    using F = spot::formula;
    // Keep an identical shared subformula intact, even across a flattened prefix.
    while (operands.size () > 1 && operands[0] == operands[1])
      operands = operands.subspan (1);
    if (operands.size () == 1)
      return operands.front ();
    const auto neutral = kind == spot::op::And ? F::tt () : F::ff ();
    const auto absorbing = kind == spot::op::And ? F::ff () : F::tt ();
    std::unordered_set<F> seen;
    std::vector<F> args;
    for (auto& operand : operands) {
      if (operand == absorbing)
        return absorbing;
      if (operand == neutral || !seen.insert (operand).second)
        continue;
      // Cached subformulas can share children with other operands in this batch.
      if (operand.is (kind)) {
        for (auto child : operand)
          if (seen.insert (child).second)
            args.push_back (std::move (child));
      }
      else
        args.push_back (std::move (operand));
    }
    if (spot_operands)
      *spot_operands += args.size ();
    return F::multop (kind, std::move (args));
  }

  // The optional counter sums the operands passed to Spot's And/Or constructors.
  inline spot::formula from_ast (const TlsfAstNode* root, size_t* spot_operands = nullptr) {
    using node_ptr = const TlsfAstNode*;
    // Only repeated edges need a formula cache. The temporary set dies before Spot construction.
    std::vector<node_ptr> repeated;
    {
      std::pmr::monotonic_buffer_resource storage;
      std::pmr::unordered_set<node_ptr> seen (&storage);
      std::vector<node_ptr> pending {root};
      while (!pending.empty ()) {
        auto node = pending.back ();
        pending.pop_back ();
        if (seen.insert (node).second) {
          const auto count = tlsf_ast_node_child_count (node);
          for (unsigned i = 0; i < count; ++i)
            pending.push_back (tlsf_ast_node_child (node, i));
        }
        else
          repeated.push_back (node);
      }
    }
    std::unordered_map<node_ptr, spot::formula> shared;
    shared.reserve (repeated.size ());
    for (auto node : repeated)
      shared.try_emplace (node);

    struct frame {
        node_ptr node;
        TlsfAstKind kind;
        unsigned count;
        size_t first_operand;
        spot::formula* memo;
        bool flatten;
        unsigned next = 0;
    };
    std::vector<frame> stack;
    std::vector<spot::formula> operands;
    const auto visit = [&] (node_ptr node, TlsfAstKind parent) {
      auto entry = shared.find (node);
      auto* memo = entry == shared.end () ? nullptr : &entry->second;
      if (memo && *memo)
        operands.push_back (*memo);
      else {
        const auto kind = tlsf_ast_node_kind (node);
        const bool flatten =
            !memo && kind == parent && (kind == TLSF_AST_AND || kind == TLSF_AST_OR);
        stack.push_back (
            {node, kind, tlsf_ast_node_child_count (node), operands.size (), memo, flatten});
      }
    };
    visit (root, TLSF_AST_KIND_COUNT);
    while (!stack.empty ()) {
      auto& f = stack.back ();
      if (f.next < f.count) {
        visit (tlsf_ast_node_child (f.node, f.next++), f.kind);
        continue;
      }
      // An unshared prefix leaves its operands on the stack for the enclosing And/Or.
      if (!f.flatten) {
        spot::formula result;
        if (operands.size () - f.first_operand > 2)
          result = build_batch (f.kind == TLSF_AST_AND ? spot::op::And : spot::op::Or,
                                std::span (operands).subspan (f.first_operand), spot_operands);
        else
          result = build_node (
              f.node, [&] (unsigned i) { return std::move (operands[f.first_operand + i]); },
              spot_operands);
        if (f.memo)
          *f.memo = result;
        operands.resize (f.first_operand);
        operands.push_back (std::move (result));
      }
      stack.pop_back ();
    }
    return std::move (operands.back ());
  }

}  // namespace acacia::tlsf_frontend
