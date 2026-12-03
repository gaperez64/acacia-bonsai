#include "tlsf_spot.hh"

#include "tlsf_frontend.hh"
#include "tlsf_parenthesized.hh"

#include <deque>
#include <fstream>

namespace {
  void check_atoms (const char* path) {
    using F = spot::formula;
    std::ifstream source (path);
    if (!source)
      throw std::runtime_error ("cannot open atom fixture");
    const std::string text {std::istreambuf_iterator<char> (source), {}};
    const auto freq = F::ap ("freq"), m = F::ap ("m"), t = F::ap ("true");
    const auto mealy = acacia::tlsf_frontend::parse (text);
    if (mealy.formula != F::Implies (F::And (F::X (freq), F::X (m)), t) ||
        mealy.formula != parse_parenthesized (mealy.ast.get ()))
      throw std::runtime_error ("conversion lost a Mealy input shift or atom");

    const auto declared = tlsf::convert (text, nullptr);
    const auto moore = acacia::tlsf_frontend::from_ast (tlsf_ast_root (declared.ast.get ()));
    if (declared.effective_target != "Moore" || moore != F::Implies (F::And (freq, m), t) ||
        moore != parse_parenthesized (declared.ast.get ()))
      throw std::runtime_error ("declared Moore objective differs");

    // The alternate public AST preserves source case.
    std::unique_ptr<TlsfAst, decltype (&tlsf_ast_free)> ast (
        tlsf_ast_from_string (text.c_str (), nullptr), tlsf_ast_free);
    if (!ast || acacia::tlsf_frontend::from_ast (tlsf_ast_root (ast.get ())) !=
                    F::Implies (F::And (F::ap ("Freq"), F::ap ("M")), F::ap ("TRUE")))
      throw std::runtime_error ("builder changed an AST atom name");
  }

  void check_table_one () {
    // TLSF v1.2 Table 1, tightest first: && (12), -> (14), W (15), U (16), R (17, left).
    const auto check = [] (std::string input, const char* expected) {
      auto spec = acacia::tlsf_frontend::parse (
          R"(INFO { TITLE: "Table 1" SEMANTICS: Mealy TARGET: Mealy }
MAIN { INPUTS { p; q; a; b; c; d; } OUTPUTS { r; e; f; } GUARANTEE { )" +
          input + "; } }");
      const auto reference = spot::parse_infix_psl (expected);
      if (!reference.errors.empty () || spec.formula != reference.f)
        throw std::runtime_error ("wrong TLSF Table 1 grouping for " + input);
    };
    check ("p && q U r", R"(("p" && "q") U "r")");
    check ("p R q R r", R"(("p" R "q") R "r")");
    check ("a -> b U c W d R e R f", R"(((("a" -> "b") U ("c" W "d")) R "e") R "f")");
  }

  void check_wide (std::string op, spot::op kind) {
    const auto spec = tlsf::convert (
        R"(INFO { TITLE: "wide bus" SEMANTICS: Mealy TARGET: Mealy }
GLOBAL { PARAMETERS { n = 4096; } }
MAIN { OUTPUTS { y[n]; } GUARANTEE { )" +
            op + "[0 <= k < n] y[k]; } }",
        "Mealy");
    std::vector<spot::formula> atoms;
    for (const auto& ap : spec.outputs)
      atoms.push_back (spot::formula::ap (ap));
    const auto expected = spot::formula::multop (kind, std::move (atoms));
    // Spot increments its formula ID for each construction. With the APs interned,
    // a single n-ary call constructs only the root between the two fresh markers.
    const auto before = spot::formula::ap ("before wide").id ();
    const auto result = acacia::tlsf_frontend::from_ast (tlsf_ast_root (spec.ast.get ()));
    const auto after = spot::formula::ap ("after wide").id ();
    if (!result.is (kind) || result.size () != 4096 || result != expected || after - before > 2)
      throw std::runtime_error ("wide " + op + " did not build one n-ary formula");

    std::deque<Node> shared {*reinterpret_cast<const Node*> (tlsf_ast_root (spec.ast.get ()))};
    for (unsigned depth = 0; depth < 64; ++depth) {
      auto* seed = &shared.back ();
      auto& pair = shared.emplace_back ();
      pair.kind = kind == spot::op::And ? NODE_AND : NODE_OR;
      pair.lhs = pair.rhs = seed;
      // On alternate levels, flatten (seed op seed) op seed into a three-operand batch.
      if (depth % 2) {
        auto& triple = shared.emplace_back ();
        triple.kind = pair.kind;
        triple.lhs = &pair;
        triple.rhs = seed;
      }
    }
    size_t operands = 0;
    const auto built = acacia::tlsf_frontend::from_ast (
        reinterpret_cast<const TlsfAstNode*> (&shared.back ()), &operands);
    if (built != expected || operands != 4096)
      throw std::runtime_error ("shared " + op + " rebuilt the wide seed");
  }

  void check_repeated_bus (std::string op, spot::op kind) {
    const auto spec = tlsf::convert (
        R"(INFO { TITLE: "two repeating bits" SEMANTICS: Mealy TARGET: Mealy }
MAIN { OUTPUTS { y[2]; } GUARANTEE { )" +
            op + "[0 <= k < 32000] y[k % 2]; } }",
        "Mealy");
    size_t operands = 0;
    const auto built =
        acacia::tlsf_frontend::from_ast (tlsf_ast_root (spec.ast.get ()), &operands);
    const auto expected =
        spot::formula::multop (kind, {spot::formula::ap ("y_0"), spot::formula::ap ("y_1")});
    if (built != expected || built != parse_parenthesized (spec.ast.get ()) || operands != 2)
      throw std::runtime_error ("repeated " + op + " did not pass just the two bus bits to Spot");
  }

  void check_batch_constants (spot::op kind) {
    using F = spot::formula;
    const auto neutral = kind == spot::op::And ? F::tt () : F::ff ();
    const auto absorbing = kind == spot::op::And ? F::ff () : F::tt ();
    const auto p = F::ap ("p"), q = F::ap ("q"), r = F::ap ("r");
    const auto check = [kind] (std::vector<F> operands) {
      const auto expected = F::multop (kind, operands);
      if (acacia::tlsf_frontend::build_batch (kind, operands) != expected)
        throw std::runtime_error ("filtered batch differs from Spot");
    };
    check ({neutral, neutral, neutral});
    check ({F::multop (kind, {p, q}), neutral, F::multop (kind, {q, r}), p});
    check ({p, absorbing, q});
  }

  void check_rejected (NodeKind kind, std::string_view diagnostic) {
    Node atom {};
    atom.kind = NODE_TRUE;
    Node node {};
    node.kind = kind;
    node.arg = &atom;
    try {
      acacia::tlsf_frontend::from_ast (reinterpret_cast<const TlsfAstNode*> (&node));
    } catch (const std::runtime_error& e) {
      if (std::string_view (e.what ()).contains (diagnostic))
        return;
      throw;
    }
    throw std::runtime_error ("accepted an unsupported TLSF node");
  }

  void check_sharing () {
    // At depth n the tree would contain 2^n copies of the atom.
    std::vector<Node> nodes (65537);
    nodes[0].kind = NODE_AP;
    nodes[0].name = "p";
    for (size_t i = 1; i < nodes.size (); ++i) {
      nodes[i].kind = NODE_AND;
      nodes[i].lhs = nodes[i].rhs = &nodes[i - 1];
    }
    size_t operands = 0;
    const auto result = acacia::tlsf_frontend::from_ast (
        reinterpret_cast<const TlsfAstNode*> (&nodes.back ()), &operands);
    if (result != spot::formula::ap ("p") || operands != 0)
      throw std::runtime_error ("shared conjunction changed its operand");
  }
}

int main (int argc, char** argv) {
  if (argc != 2)
    return 2;
  check_atoms (argv[1]);
  check_table_one ();
  check_wide ("&&", spot::op::And);
  check_wide ("||", spot::op::Or);
  check_repeated_bus ("&&", spot::op::And);
  check_repeated_bus ("||", spot::op::Or);
  check_batch_constants (spot::op::And);
  check_batch_constants (spot::op::Or);
  check_rejected (NODE_X_STRONG, "finite-only");
  check_rejected (NODE_INT, "unlowered");
  check_sharing ();
}
