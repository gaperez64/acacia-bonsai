#pragma once

#include <tlsf/ast_api.h>
extern "C" {
#include "print_ltlxba.h"
}

#include <cstdlib>
#include <memory>
#include <spot/tl/parse.hh>
#include <sstream>
#include <stdexcept>

inline spot::formula parse_printed_objective (const Node* root, bool quote_atoms,
                                              size_t* printed_bytes = nullptr) {
  char* text = nullptr;
  size_t size = 0;
  auto* stream = open_memstream (&text, &size);
  if (!stream)
    throw std::runtime_error ("cannot open formula stream");
  const bool printed = quote_atoms ? print_quoted_ltl (stream, root, false, false)
                                   : print_ltl (stream, root, LTL_FMT_LTLXBA, true, false, false);
  const int closed = fclose (stream);
  std::unique_ptr<char, decltype (&std::free)> owner (text, std::free);
  if (!printed || closed)
    throw std::runtime_error ("cannot print fully parenthesized TLSF objective");
  if (printed_bytes)
    *printed_bytes = size;
  auto parsed = spot::parse_infix_psl ({text, size});
  if (!parsed.f || !parsed.errors.empty ()) {
    std::ostringstream errors;
    parsed.format_errors (errors);
    throw std::runtime_error ("invalid fully parenthesized TLSF objective: " + errors.str ());
  }
  return parsed.f;
}

inline spot::formula parse_parenthesized (const TlsfAst* ast) {
  return parse_printed_objective (reinterpret_cast<const Node*> (tlsf_ast_root (ast)), true);
}
