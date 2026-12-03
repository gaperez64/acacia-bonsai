#pragma once

#include <tlsf/ast_api.h>
extern "C" {
#include "print_ltlxba.h"
}

#include <cstdlib>
#include <deque>
#include <memory>
#include <spot/misc/escape.hh>
#include <spot/tl/parse.hh>
#include <sstream>
#include <stdexcept>

inline std::string print_parenthesized (const Node* root) {
  char* text = nullptr;
  size_t size = 0;
  auto* stream = open_memstream (&text, &size);
  if (!stream)
    throw std::runtime_error ("cannot open formula stream");
  const bool printed = print_ltl (stream, root, LTL_FMT_LTLXBA, true, false, false);
  const int closed = fclose (stream);
  std::unique_ptr<char, decltype (&std::free)> owner (text, std::free);
  if (!printed || closed)
    throw std::runtime_error ("cannot print fully parenthesized TLSF objective");
  return {text, size};
}

inline spot::formula parse_printed_objective (const Node* root, size_t* printed_bytes = nullptr) {
  const auto text = print_parenthesized (root);
  if (printed_bytes)
    *printed_bytes = text.size ();
  auto parsed = spot::parse_infix_psl (text);
  if (!parsed.f || !parsed.errors.empty ()) {
    std::ostringstream errors;
    parsed.format_errors (errors);
    throw std::runtime_error ("invalid fully parenthesized TLSF objective: " + errors.str ());
  }
  return parsed.f;
}

// The pinned printer offers full parentheses and quoted atoms separately. Give its
// full-parentheses mode a private tree with quoted names, preserving genuine constants.
inline spot::formula parse_parenthesized (const TlsfAst* ast) {
  std::deque<Node> nodes {*reinterpret_cast<const Node*> (tlsf_ast_root (ast))};
  std::deque<std::string> names;
  for (size_t i = 0; i < nodes.size (); ++i) {
    auto& node = nodes[i];
    if (node.kind == NODE_AP)
      node.name = names.emplace_back ('"' + spot::escape_str (node.name) + '"').c_str ();
    else {
      switch (tlsf_ast_node_child_count (reinterpret_cast<const TlsfAstNode*> (&node))) {
        case 1: node.arg = &nodes.emplace_back (*node.arg); break;
        case 2:
          node.lhs = &nodes.emplace_back (*node.lhs);
          node.rhs = &nodes.emplace_back (*node.rhs);
          break;
      }
    }
  }
  return parse_printed_objective (&nodes.front ());
}
