#include "arg_parser.hh"

#include "phase_records.hh"
#include "solver/aiger_mode.hh"
#include "utils/parse_text.hh"

#include <charconv>
#include <cmath>
#include <utility>

/**
 * Process the specified input (-i) argument. This is a comma-separated list uncontrollable
 * atomic propositions.
 * @param arg The comma-separated list of inputs.
 * @param result The struct that will contain the parsed and processed argument values.
 */
void process_arg_input (const std::string& arg, arg_parse_result& result) {
  result.inputs_specified = true;
  acacia::append_ap_list (arg, result.objective.inputs);
}

/**
 * Process the specified output (-o) argument. This is a comma-separated list controllable atomic
 * propositions.
 * @param arg The comma-separated list of outputs.
 * @param result The struct that will contain the parsed and processed argument values.
 */
void process_arg_output (const std::string& arg, arg_parse_result& result) {
  result.outputs_specified = true;
  acacia::append_ap_list (arg, result.objective.outputs);
}

/**
 * Print the help menu for the specified program name.
 */
void show_help (const char* program_name) {
  std::cout
      << "Usage: " << program_name << " [OPTIONS]\n"
      << "Check realizability for LTL specifications.\n\n"
      << "Allowed options:\n"
      << "  -h, --help        print this help message\n"
      << "  -s FILE           synthesize controller and store in FILE\n"
      << "  --aiger-mode MODE  Spot encoding (default isop): ite|isop|both|optim\n"
      << "                    with +dc, +ud, +sub0|+sub1|+sub2 in any order;\n"
      << "                    comma-separated alternatives keep the smallest circuit\n"
      << "                    a canonical subset of Spot's syntax: no empty components\n"
      << "  --aiger-abc on|off Shrink controllers (-s only; default on with ABC, off otherwise)\n"
      << "  --parity-mealy-reduction MODE  with -s only: none|bisim|bisim-output|reselect "
         "(default)\n"
      << "                    skip above 512 states, 8192 edges or 65536 label BDD nodes\n"
      << "  -V, --version     print program version and configuration\n"
      << "  -f STRING         process the formula STRING\n"
      << "  -F VAL            process formula in file VAL\n"
      << "  -T, --tlsf FILE   process a TLSF specification natively\n"
      << "  -i PROPS          comma-separated list of uncontrollable (a.k.a. input) "
         "atomic propositions\n"
      << "  -o PROPS          comma-separated list of controllable (a.k.a. output) atomic "
         "propositions\n"
      << "  -K VAL            final value of K, or unique value if M is not specified\n"
      << "  -M VAL            starting value of K\n"
      << "  -I VAL            increment value for K, used when M < K\n"
      << "  -r LIST           check realizability using comma-separated [small|any]\n"
      << "  -u LIST           check unrealizability using comma-separated\n"
      << "                    [automaton|formula]; both is an alias for the pair\n"
      << "                    mentioning a check selects it; mentioning neither runs\n"
      << "                    both checks with their build defaults\n"
      << "                    the head of -r is the primary translator preference used\n"
      << "                    by unrealizability checks; -s truncates -r to its head\n"
      << "                    migration: legacy bare -r and -U now fail; bare -u LIST\n"
      << "                    now selects unrealizability only\n"
      << "  --unreal-translation-pref VAL\n"
      << "                    set the unrealizability translator preference to\n"
      << "                    [small|any] without also selecting a realizability\n"
      << "                    check; mutually exclusive with -r\n"
      << "  --real-backend VAL       use the [backward|forward|spot-guarded|spot-guarded-sparse] "
         "game backend for real arms\n"
      << "  --real-provider VAL      use "
         "[frozen-graph|spot-lazy|spot-eager|closure-buchi|closure-buchi-eager|closure-recurrence]"
         " automaton "
         "provider (default frozen-graph)\n"
      << "  --automaton-provider VAL alias for --real-provider\n"
      << "  --unreal-provider VAL    use the same providers for formula-unreal; automaton-unreal "
         "requires frozen-graph\n"
      << "  --weakening VAL          [basic|off] (default basic)\n"
      << "  --candidate-mode VAL     [only|fallback] on candidate resource limits (default "
      << ACACIA_DEFAULT_CANDIDATE_MODE << ")\n"
      << "  --unreal-backend VAL     use the [backward|forward|spot-guarded|spot-guarded-sparse] "
         "game backend for unreal arms\n"
      << "  --arms LIST       run exactly the comma-separated portfolio arms\n"
      << "                    polarity:transform:backend[:provider], where polarity is real or\n"
      << "                    unreal for legacy arms; real transforms are small or any; unreal\n"
      << "                    transforms are formula or automaton; backends are\n"
      << "                    backward, forward, spot-guarded or spot-guarded-sparse; unreal arms "
         "use the build's\n"
      << "                    primary translation preference; mutually exclusive\n"
      << "                    with -r, -u, and per-polarity backend/translation options\n"
      << "                    provider options apply to arms without an explicit provider\n"
      << "                    closure-buchi[-eager]: spot-guarded-sparse, real or unreal:formula, "
         "decision only\n"
      << "                    closure-recurrence: real:small:backward or spot-guarded-sparse\n"
      << "                    (real:small/any or unreal:formula), decision only\n"
      << "                    both:obligation:spot: syntactic obligations, "
         "trusted Spot synthesis;\n"
      << "                    membership follows the build default; starts only when eligible;\n"
      << "                    no provider\n"
      << "                    both:parity:spot: deterministic translation, exact Buchi or parity "
         "games;\n"
      << "                    trusted decisions and controller synthesis; no provider\n"
      << "                    both:parity:oxidd: builds the tlsf-tools DPA and solves its parity "
         "game;\n"
      << "                    outside the proved grammar, uses the general construction,\n"
      << "                    validated offline on a recorded sample against a construction\n"
      << "                    proved in Lean;\n"
      << "                    requires -T, supports -s; outside the supported fragment or over\n"
      << "                    budget returns UNKNOWN; no provider\n"
      << "                    native -T arms: both:gr1:oxidd, both:gr1-lift:oxidd,\n"
      << "                    both:gr1-real-lift:oxidd,\n"
      << "                    real:gr1:oxidd, unreal:gr1:oxidd, and\n"
      << "                    real:param-lift:oxidd (realizability only), and\n"
      << "                    both:symcount:spot (count-quotiented symmetric specs);\n"
      << "                    require -T FILE;\n"
      << "                    native arms have no provider and do not support -s\n"
      << "  --budget-slots N  Keep the default budget split when running fewer workers.\n"
      << "                    Use in decision mode with a subset of the default workers.\n"
      << "                    Set N to the default worker count, including any helper.\n"
      << "  --obligation-memory-share VAL [equal|alone] (default equal)\n"
      << "                    the helper allowance is half the smaller of the memory\n"
      << "                    limit and 8 GiB (at most 4 GiB). By default, equal divides\n"
      << "                    it among launched workers. With --budget-slots, equal\n"
      << "                    uses the pinned count. Alone gives it all to the helper.\n"
      << "                    The separate 8 GiB address-space cap still applies.\n"
      << "  --parity-memory-share VAL [equal|headroom] (default headroom)\n"
      << "                    headroom enforces the equal share only when the solver's\n"
      << "                    memory scope is nearly exhausted; without a readable limit,\n"
      << "                    it behaves like equal\n"
      << "  --restriction-prepass VAL [on|off] bounded one-sided TLSF restrictions (default on; "
         "decision only)\n"
      << "  --r-prepass VAL   [on|off] R discovery/candidates in combined native arms (default "
         "on)\n"
      << "  --lift-max-predicate-arity N\n"
      << "                    predicate arity bound for native lifting (1..2147483647;\n"
      << "                    default: library default, currently 4). Raising it is sound:\n"
      << "                    the lift answers only REALIZABLE, certified by a region check\n"
      << "  --equivariance VAL [on|off] exact pre-pass in backward decision workers (default "
      << (ACACIA_ENABLE_EQUIVARIANT_SOLVER ? "on" : "off") << ")\n"
      << "                    off keeps ordinary backward solving; on requires compiled support\n"
      << "  --equivariance-budget F|DURATION|unbounded (default 3s); 0 <= F < 1\n"
      << "                    of remaining invocation budget, or a fixed 5 s reference without\n"
      << "                    a deadline; duration uses s or ms (e.g. 3s, 3000ms); cumulative\n"
      << "  --oracle-layout VAL  sparse guard storage from [scan|grouped] (default: grouped)\n"
      << "  --spot-fast VAL   use Spot NBA fast path from [off|det]\n"
      << "  --translation-effort VAL  native translation effort [high|medium|low]\n"
      << "                    build default: " << ACACIA_DEFAULT_TRANSLATION_EFFORT << '\n'
      << "                    when given, replaces the build default entirely (implicit level "
         "high)\n"
      << "                    comma-separated LEVEL and ARM=LEVEL entries; one bare level sets\n"
      << "                    the default; arm overrides win, with the last override used\n"
      << "                    overrides apply only to translating arms (frozen-graph, and\n"
      << "                    closure-recurrence with --candidate-mode fallback)\n"
      << "                    ARM must match a selected translation arm exactly; :provider may\n"
      << "                    be omitted only if unique; if given, it matches the effective "
         "provider\n"
      << "                    build overrides without an active translating arm are ignored;\n"
      << "                    runtime overrides for inactive or unsupported arms are errors\n"
      << "  -v                verbose mode, can be repeated for more verbosity\n"
      << "Exit status:\n"
      << "\t" << (int) EXIT_CODE_REAL << "   if the input problem is realizable\n"
      << "\t" << (int) EXIT_CODE_UNREAL << "   if it is unrealizable\n"
      << "\t" << (int) EXIT_CODE_UNKNOWN << "   if this could not be decided\n"
      << "\t" << (int) EXIT_CODE_ERROR << "   if any error has been reported" << '\n';
  print_version (std::cout);
}

bool case_insensitive_char_equals (char a, char b) {
  return std::tolower (static_cast<unsigned char> (a)) ==
         std::tolower (static_cast<unsigned char> (b));
}

bool case_insensitive_equals (std::string_view lhs, std::string_view rhs) {
  return std::ranges::equal (lhs, rhs, case_insensitive_char_equals);
}

template <typename Strategy, typename AddValue>
std::vector<Strategy> process_strategy_list (const std::string& arg, const char* option,
                                             AddValue add_value) {
  std::vector<Strategy> strategies;
  std::istringstream values (arg);
  std::string value;
  while (std::getline (values, value, ',')) {
    value = acacia::trim_text (value);
    if (value.empty ())
      error (EXIT_CODE_ERROR, "Error: empty strategy in -%s list.\n", option);
    add_value (value, strategies);
  }
  if (strategies.empty () or arg.back () == ',')
    error (EXIT_CODE_ERROR, "Error: empty strategy in -%s list.\n", option);
  return strategies;
}

template <typename Strategy>
void append_strategy (Strategy strategy, std::vector<Strategy>& strategies, const char* option,
                      const std::string& name) {
  if (std::ranges::find (strategies, strategy) != strategies.end ())
    error (EXIT_CODE_ERROR, "Error: duplicate strategy %s in -%s list.\n", name.c_str (), option);
  strategies.push_back (strategy);
}

void process_arg_real (const std::string& arg, arg_parse_result& result) {
  result.real_strategies = process_strategy_list<TRANSLATION_PREF_T> (
      arg, "r", [] (const std::string& value, auto& strategies) {
        if (case_insensitive_equals (value, "small"))
          append_strategy<TRANSLATION_PREF_T> (spot::postprocessor::Small, strategies, "r", value);
        else if (case_insensitive_equals (value, "any"))
          append_strategy<TRANSLATION_PREF_T> (spot::postprocessor::Any, strategies, "r", value);
        else
          error (EXIT_CODE_ERROR, "Error: unexpected realizability strategy %s.\n",
                 value.c_str ());
      });
  result.primary_translation_pref = result.real_strategies->front ();
}

void process_arg_unreal_translation_pref (const std::string& arg, arg_parse_result& result) {
  const std::string value = acacia::trim_text (arg);
  if (case_insensitive_equals (value, "small"))
    result.primary_translation_pref = spot::postprocessor::Small;
  else if (case_insensitive_equals (value, "any"))
    result.primary_translation_pref = spot::postprocessor::Any;
  else
    error (EXIT_CODE_ERROR, "Error: unexpected unreal translation preference %s.\n",
           value.c_str ());
}

void process_arg_unreal (const std::string& arg, arg_parse_result& result) {
  result.unreal_strategies = process_strategy_list<UNREAL_X_T> (
      arg, "u", [] (const std::string& value, auto& strategies) {
        if (case_insensitive_equals (value, "automaton"))
          append_strategy (UNREAL_X_AUTOMATON, strategies, "u", value);
        else if (case_insensitive_equals (value, "formula"))
          append_strategy (UNREAL_X_FORMULA, strategies, "u", value);
        else if (case_insensitive_equals (value, "both")) {
          append_strategy (UNREAL_X_FORMULA, strategies, "u", value);
          append_strategy (UNREAL_X_AUTOMATON, strategies, "u", value);
        }
        else
          error (EXIT_CODE_ERROR, "Error: unexpected unrealizability strategy %s.\n",
                 value.c_str ());
      });
}

std::vector<TRANSLATION_PREF_T> default_real_strategies () { return {ACACIA_TRANSLATION_PREF}; }

std::vector<UNREAL_X_T> default_unreal_strategies () {
  return {UNREAL_X_FORMULA, UNREAL_X_AUTOMATON};
}

void process_arg_spot_fast (const std::string& arg, arg_parse_result& result) {
  if (case_insensitive_equals (arg, "off"))
    result.spot_fast = SPOT_FAST_OFF;
  else if (case_insensitive_equals (arg, "det"))
    result.spot_fast = SPOT_FAST_DET;
  else if (case_insensitive_equals (arg, "det-and-gfg") or
           case_insensitive_equals (arg, "det_and_gfg") or
           case_insensitive_equals (arg, "gfg-decision") or case_insensitive_equals (arg, "gfg"))
    error (EXIT_CODE_ERROR,
           "Error: the GFG Spot fast path was removed (see issue #346); use off or det\n");
  else
    error (EXIT_CODE_ERROR, "Error: unexpected Spot fast-path option %s\n", arg.c_str ());
}

void process_arg_provider (const std::string& arg, acacia::automaton_provider& provider,
                           const char* option) {
  const auto parsed = acacia::parse_automaton_provider (arg);
  if (not parsed)
    error (EXIT_CODE_ERROR,
           "Error: unexpected value %s for --%s; expected frozen-graph, spot-lazy or spot-eager, "
           "closure-buchi, closure-buchi-eager or closure-recurrence.\n",
           arg.c_str (), option);
  provider = *parsed;
#if !ACACIA_SPOT_GUARDED_BACKEND
  if (acacia::is_closure_provider (provider))
    error (EXIT_CODE_ERROR,
           "Error: closure-buchi requires a binary built with "
           "-Dacacia_spot_guarded_backend=true.\n");
#endif
#if !ACACIA_SPOT_LAZY_PROVIDER
  if (provider == acacia::automaton_provider::spot_lazy ||
      provider == acacia::automaton_provider::spot_eager)
    error (EXIT_CODE_ERROR,
           "Error: unsupported configuration: --%s requests %s, but this binary was "
           "built without the Spot lazy provider (ACACIA_SPOT_LAZY_PROVIDER); configure with "
           "-Dacacia_spot_lazy_provider=true.\n",
           option, arg.c_str ());
#endif
}

void process_arg_game_backend (const std::string& arg, acacia::game_backend& backend,
                               const char* option) {
  if (auto parsed = acacia::parse_game_backend (arg); parsed.has_value ()) {
    backend = *parsed;
#if !ACACIA_FORWARD_SAFETY_SOLVER
    if (backend == acacia::game_backend::forward)
      error (EXIT_CODE_ERROR,
             "Error: --%s requests the forward backend, but this binary was built "
             "without the forward safety solver (ACACIA_FORWARD_SAFETY_SOLVER); configure with "
             "-Dacacia_forward_safety_solver=true.\n",
             option);
#endif
#if !ACACIA_SPOT_GUARDED_BACKEND
    if (acacia::is_guarded_backend (backend))
      error (EXIT_CODE_ERROR,
             "Error: --%s requests spot-guarded, but this binary was built without the "
             "Spot guarded backend (ACACIA_SPOT_GUARDED_BACKEND); configure with "
             "-Dacacia_spot_guarded_backend=true.\n",
             option);
#endif
  }
  else
    error (EXIT_CODE_ERROR,
           "Error: unexpected value %s for --%s; expected backward, forward, spot-guarded or "
           "spot-guarded-sparse.\n",
           arg.c_str (), option);
}

void process_arg_arms (const std::string& arg, arg_parse_result& result) {
  auto parsed = parse_portfolio_arms (arg);
  switch (parsed.error) {
    case portfolio_arm_parse_error::none: break;
    case portfolio_arm_parse_error::empty_list:
      error (EXIT_CODE_ERROR, "Error: --arms requires at least one arm.\n");
      break;
    case portfolio_arm_parse_error::empty_spec:
      error (EXIT_CODE_ERROR, "Error: empty arm in --arms list.\n");
      break;
    case portfolio_arm_parse_error::malformed_spec:
      error (EXIT_CODE_ERROR,
             "Error: invalid field count in --arms spec %s; expected "
             "polarity:transform:backend[:provider]; native forms are "
             "both:gr1:oxidd, both:gr1-lift:oxidd, both:gr1-real-lift:oxidd, real:gr1:oxidd, "
             "unreal:gr1:oxidd, and real:param-lift:oxidd without a provider.\n",
             parsed.spec.c_str ());
      break;
    case portfolio_arm_parse_error::polarity:
      error (EXIT_CODE_ERROR,
             "Error: invalid polarity %s in --arms spec %s; expected real, unreal, or both for "
             "gr1.\n",
             parsed.value.c_str (), parsed.spec.c_str ());
      break;
    case portfolio_arm_parse_error::real_transform:
      error (EXIT_CODE_ERROR,
             "Error: invalid transform %s in --arms spec %s; real arms accept small or any "
             "(or gr1, gr1-lift, gr1-real-lift, or param-lift with oxidd).\n",
             parsed.value.c_str (), parsed.spec.c_str ());
      break;
    case portfolio_arm_parse_error::unreal_transform:
      error (EXIT_CODE_ERROR,
             "Error: invalid transform %s in --arms spec %s; unreal arms accept formula, "
             "automaton, or gr1.\n",
             parsed.value.c_str (), parsed.spec.c_str ());
      break;
    case portfolio_arm_parse_error::backend:
      error (EXIT_CODE_ERROR,
             "Error: invalid backend %s in --arms spec %s; expected backward, forward, "
             "spot-guarded or spot-guarded-sparse.\n",
             parsed.value.c_str (), parsed.spec.c_str ());
      break;
    case portfolio_arm_parse_error::provider:
      error (EXIT_CODE_ERROR, "Error: invalid provider %s in --arms spec %s.\n",
             parsed.value.c_str (), parsed.spec.c_str ());
      break;
    case portfolio_arm_parse_error::native_provider:
      error (EXIT_CODE_ERROR, "Error: native arm %s does not accept a provider.\n",
             parsed.spec.c_str ());
      break;
    case portfolio_arm_parse_error::native_transform:
      error (EXIT_CODE_ERROR, "Error: parameter lifting is realizability only.\n");
      break;
    case portfolio_arm_parse_error::gr1_lift_polarity:
      error (EXIT_CODE_ERROR, "Error: gr1-lift or gr1-real-lift requires both polarity.\n");
      break;
    case portfolio_arm_parse_error::both_transform:
      error (EXIT_CODE_ERROR,
             "Error: polarity both requires an exact decision arm in --arms spec %s.\n",
             parsed.spec.c_str ());
      break;
    case portfolio_arm_parse_error::native_backend:
      error (EXIT_CODE_ERROR, "Error: native arm %s requires the oxidd backend.\n",
             parsed.spec.c_str ());
      break;
    case portfolio_arm_parse_error::parity_spec:
      error (EXIT_CODE_ERROR,
             "Error: parity arms require both:parity:spot or both:parity:oxidd without a provider.\n");
      break;
    case portfolio_arm_parse_error::symcount_spec:
      error (EXIT_CODE_ERROR,
             "Error: symcount arms require both:symcount:spot without a provider.\n");
      break;
    case portfolio_arm_parse_error::obligation_spec:
      error (EXIT_CODE_ERROR,
             "Error: obligation arms require both:obligation:spot without a provider.\n");
      break;
    case portfolio_arm_parse_error::duplicate:
      error (EXIT_CODE_ERROR, "Error: duplicate arm %s in --arms list.\n", parsed.spec.c_str ());
      break;
  }

#if !ACACIA_FORWARD_SAFETY_SOLVER
  for (const auto& arm : parsed.arms)
    if (arm.kind == portfolio_arm_kind::legacy &&
        arm.legacy->backend == acacia::game_backend::forward)
      error (EXIT_CODE_ERROR,
             "Error: --arms requests the forward backend, but this binary was built "
             "without the forward safety solver (ACACIA_FORWARD_SAFETY_SOLVER); "
             "configure with -Dacacia_forward_safety_solver=true.\n");
#endif
#if !ACACIA_SPOT_GUARDED_BACKEND
  for (const auto& arm : parsed.arms)
    if (arm.kind == portfolio_arm_kind::legacy && acacia::is_guarded_backend (arm.legacy->backend))
      error (EXIT_CODE_ERROR,
             "Error: --arms requests spot-guarded, but this binary was built without the "
             "Spot guarded backend (ACACIA_SPOT_GUARDED_BACKEND); configure with "
             "-Dacacia_spot_guarded_backend=true.\n");
#endif
  result.arms = std::move (parsed.arms);
}

void process_formula_file (const std::string& arg, arg_parse_result& result) {
  std::ifstream file (arg.c_str ());
  if (not file)
    error (EXIT_CODE_ERROR, "Error: unable to open file %s\n", arg.c_str ());
  std::stringstream buffer;
  buffer << file.rdbuf ();
  result.ltl_text = buffer.str ();
}

void process_tlsf_file (const std::string& arg, arg_parse_result& result) {
  acacia::phase_scope snapshot_phase ("legacy_parent", "source_snapshot");
  std::ifstream file (arg, std::ios::binary);
  if (not file)
    error (EXIT_CODE_ERROR, "Error: unable to open TLSF file %s\n", arg.c_str ());
  std::ostringstream buffer;
  buffer << file.rdbuf ();
  if (file.bad ())
    error (EXIT_CODE_ERROR, "Error: unable to read TLSF file %s\n", arg.c_str ());
  result.tlsf_source = buffer.str ();
  char sha256[65];
  if (tlsf_pipeline_source_sha256 (result.tlsf_source.data (), result.tlsf_source.size (), sha256))
    result.tlsf_sha256 = sha256;
  // An invalid byte span is still handed to the native API, which reports a
  // structured decline. Legacy conversion retains its historical CLI error.
  result.tlsf_specified = true;
}

uint64_t outer_deadline_ns () {
  const char* value = std::getenv ("ACACIA_OUTER_DEADLINE_MONOTONIC");
  if (!value || !*value)
    return 0;
  char* end = nullptr;
  errno = 0;
  const long double seconds = std::strtold (value, &end);
  if (errno || end == value || *end || !std::isfinite (seconds) || seconds <= 0 ||
      seconds >= static_cast<long double> (UINT64_MAX) / 1000000000.0L)
    error (EXIT_CODE_ERROR, "Error: invalid ACACIA_OUTER_DEADLINE_MONOTONIC.\n");
  return std::max<uint64_t> (1, static_cast<uint64_t> (seconds * 1000000000.0L));
}

/**
 * Function that parses the arguments into an ArgParseResult object.
 *
 * @param argc The value of 'argc', as passed to main().
 * @param argv The value of 'argv', as passed to main().
 *
 * @return ArgParseResult object with the argument values.
 */
arg_parse_result arg_parser (int argc, char** argv) {
  arg_parse_result retval;
  std::vector<std::string> effort_values;
  int opt;
  std::optional<int> sgn_k = std::nullopt;
  std::optional<int> sgn_kmin = std::nullopt;
  static constexpr int OPT_AIGER_MODE = 1020;
  static constexpr int OPT_AIGER_ABC = 1022;
  static constexpr int OPT_BUDGET_SLOTS = 1023;
  static constexpr int OPT_PARITY_MEALY_REDUCTION = 1021;
  static constexpr int OPT_RESTRICTION_PREPASS = 1019;
  static constexpr int OPT_ORACLE_LAYOUT = 1014;
  static constexpr int OPT_OBLIGATION_MEMORY_SHARE = 1015;
  static constexpr int OPT_PARITY_MEMORY_SHARE = 1016;
  static constexpr int OPT_TRANSLATION_EFFORT = 1017;
  static constexpr int OPT_LIFT_MAX_PREDICATE_ARITY = 1018;
  static constexpr int OPT_SPOT_FAST = 1000;
  static constexpr int OPT_UNREAL_TRANSLATION_PREF = 1001;
  static constexpr int OPT_REAL_BACKEND = 1002;
  static constexpr int OPT_UNREAL_BACKEND = 1003;
  static constexpr int OPT_ARMS = 1004;
  static constexpr int OPT_REAL_PROVIDER = 1005;
  static constexpr int OPT_UNREAL_PROVIDER = 1006;
  static constexpr int OPT_CANDIDATE_MODE = 1007;
  static constexpr int OPT_WEAKENING = 1011;
  static constexpr int OPT_WEAKENING_ATTEMPT_MS = 1012;
  static constexpr int OPT_WEAKENING_TOTAL_MS = 1013;
  static constexpr int OPT_R_PREPASS = 1008;
  static constexpr int OPT_EQUIVARIANCE = 1009;
  static constexpr int OPT_EQUIVARIANCE_BUDGET = 1010;
  bool unreal_translation_pref_specified = false;
  bool real_backend_specified = false;
  bool unreal_backend_specified = false;
  static option long_options[] = {
      {"version", no_argument, nullptr, 'V'},
      {"help", no_argument, nullptr, 'h'},
      {"oracle-layout", required_argument, nullptr, OPT_ORACLE_LAYOUT},
      {"aiger-mode", required_argument, nullptr, OPT_AIGER_MODE},
      {"aiger-abc", required_argument, nullptr, OPT_AIGER_ABC},
      {"parity-mealy-reduction", required_argument, nullptr, OPT_PARITY_MEALY_REDUCTION},
      {"spot-fast", required_argument, nullptr, OPT_SPOT_FAST},
      {"translation-effort", required_argument, nullptr, OPT_TRANSLATION_EFFORT},
      {"unreal-translation-pref", required_argument, nullptr, OPT_UNREAL_TRANSLATION_PREF},
      {"real-backend", required_argument, nullptr, OPT_REAL_BACKEND},
      {"unreal-backend", required_argument, nullptr, OPT_UNREAL_BACKEND},
      {"arms", required_argument, nullptr, OPT_ARMS},
      {"budget-slots", required_argument, nullptr, OPT_BUDGET_SLOTS},
      {"obligation-memory-share", required_argument, nullptr, OPT_OBLIGATION_MEMORY_SHARE},
      {"parity-memory-share", required_argument, nullptr, OPT_PARITY_MEMORY_SHARE},
      {"real-provider", required_argument, nullptr, OPT_REAL_PROVIDER},
      {"automaton-provider", required_argument, nullptr, OPT_REAL_PROVIDER},
      {"unreal-provider", required_argument, nullptr, OPT_UNREAL_PROVIDER},
      {"candidate-mode", required_argument, nullptr, OPT_CANDIDATE_MODE},
      {"weakening", required_argument, nullptr, OPT_WEAKENING},
      {"weakening-attempt-ms", optional_argument, nullptr, OPT_WEAKENING_ATTEMPT_MS},
      {"weakening-total-ms", optional_argument, nullptr, OPT_WEAKENING_TOTAL_MS},
      {"r-prepass", required_argument, nullptr, OPT_R_PREPASS},
      {"restriction-prepass", required_argument, nullptr, OPT_RESTRICTION_PREPASS},
      {"lift-max-predicate-arity", required_argument, nullptr, OPT_LIFT_MAX_PREDICATE_ARITY},
      {"equivariance", required_argument, nullptr, OPT_EQUIVARIANCE},
      {"equivariance-budget", required_argument, nullptr, OPT_EQUIVARIANCE_BUDGET},
      {"tlsf", required_argument, nullptr, 'T'},
      {nullptr, 0, nullptr, 0},
  };

  static constexpr const char* short_options = "hr:Vvf:F:T:i:o:I:K:M:u:s:";

  // this goes over all provided arguments and returns the argument value.
  while ((opt = getopt_long (argc, argv, short_options, long_options, nullptr)) != -1) {
    switch (opt) {
      case 'h': show_help (argv[0]); exit (0);
      case 'V': print_version (std::cout); exit (EXIT_CODE_UNKNOWN);
      case 'f':
        if (retval.tlsf_specified)
          error (EXIT_CODE_ERROR, "Error: -f/-F and -T/--tlsf are mutually exclusive.\n");
        retval.ltl_text = optarg;
        retval.formula_specified = true;
        break;
      case 'r':
        if (retval.arms.has_value ())
          error (EXIT_CODE_ERROR, "Error: -r and --arms are mutually exclusive.\n");
        if (unreal_translation_pref_specified)
          error (EXIT_CODE_ERROR,
                 "Error: -r and --unreal-translation-pref are mutually exclusive.\n");
        process_arg_real (optarg, retval);
        break;
      case 'F':
        if (retval.tlsf_specified)
          error (EXIT_CODE_ERROR, "Error: -f/-F and -T/--tlsf are mutually exclusive.\n");
        process_formula_file (optarg, retval);
        retval.formula_specified = true;
        break;
      case 'T':
        if (retval.formula_specified or retval.inputs_specified or retval.outputs_specified)
          error (EXIT_CODE_ERROR, "Error: -T/--tlsf cannot be combined with -f/-F, -i, or -o.\n");
        process_tlsf_file (optarg, retval);
        break;
      case 'i':
        if (retval.tlsf_specified)
          error (EXIT_CODE_ERROR, "Error: -i/-o and -T/--tlsf are mutually exclusive.\n");
        process_arg_input (optarg, retval);
        break;
      case 'o':
        if (retval.tlsf_specified)
          error (EXIT_CODE_ERROR, "Error: -i/-o and -T/--tlsf are mutually exclusive.\n");
        process_arg_output (optarg, retval);
        break;
      case 'I': {
        const int value = std::stoi (optarg);
        const int min_value =
            std::max (0, static_cast<int> (std::numeric_limits<VECTOR_ELT_T>::min ()));
        const int max_value = static_cast<int> (std::numeric_limits<VECTOR_ELT_T>::max ());
        if (value < min_value or value > max_value)
          error (EXIT_CODE_ERROR,
                 "Error: -I value %d is out of range; must be between %d and %d.\n", value,
                 min_value, max_value);
        retval.opt_kinc = value;
        break;
      }
      case 'K': {
        const int value = std::stoi (optarg);
        const int min_value =
            std::max (1, static_cast<int> (std::numeric_limits<VECTOR_ELT_T>::min ()));
        const int max_value = static_cast<int> (std::numeric_limits<VECTOR_ELT_T>::max ());
        if (value < min_value or value > max_value)
          error (EXIT_CODE_ERROR,
                 "Error: -K value %d is out of range; must be between %d and %d.\n", value,
                 min_value, max_value);
        sgn_k = std::make_optional<int> (value);
        retval.opt_k = value;
        break;
      }
      case 'M': {
        const int value = std::stoi (optarg);
        const int min_value =
            std::max (1, static_cast<int> (std::numeric_limits<VECTOR_ELT_T>::min ()));
        const int max_value = static_cast<int> (std::numeric_limits<VECTOR_ELT_T>::max ());
        if (value < min_value or value > max_value)
          error (EXIT_CODE_ERROR,
                 "Error: -M value %d is out of range; must be between %d and %d.\n", value,
                 min_value, max_value);
        sgn_kmin = std::make_optional<int> (value);
        break;
      }
      case 'v': retval.verbose_level++; break;
      case 'u':
        if (retval.arms.has_value ())
          error (EXIT_CODE_ERROR, "Error: -u and --arms are mutually exclusive.\n");
        process_arg_unreal (optarg, retval);
        break;
      case 's': retval.synth_fname = optarg; break;
      case OPT_AIGER_MODE: {
        acacia::synthesis::validate_aiger_mode (optarg);
        retval.aiger_mode = optarg;
        break;
      }
      case OPT_AIGER_ABC: {
        const std::string_view value {optarg};
        if (value != "on" && value != "off")
          error (EXIT_CODE_ERROR, "Error: invalid --aiger-abc '%s'; expected on|off.\n", optarg);
        if (value == "on" && !ACACIA_HAVE_ABC)
          error (EXIT_CODE_ERROR, "Error: --aiger-abc on requires a build with ABC.\n");
        retval.aiger_abc = value == "on";
        break;
      }
      case OPT_PARITY_MEALY_REDUCTION: {
        using reduction = acacia::parity_route::mealy_reduction;
        const std::string_view value {optarg};
        if (value == "none")
          retval.parity_mealy_reduction = reduction::none;
        else if (value == "bisim")
          retval.parity_mealy_reduction = reduction::bisim;
        else if (value == "bisim-output")
          retval.parity_mealy_reduction = reduction::bisim_output;
        else if (value == "reselect")
          retval.parity_mealy_reduction = reduction::reselect;
        else
          error (
              EXIT_CODE_ERROR,
              "Error: invalid --parity-mealy-reduction '%s'; expected "
              "none|bisim|bisim-output|reselect.\n",
              optarg);
        break;
      }
      case OPT_REAL_PROVIDER:
        process_arg_provider (optarg, retval.real_provider, "real-provider");
        break;
      case OPT_UNREAL_PROVIDER:
        process_arg_provider (optarg, retval.unreal_provider, "unreal-provider");
        break;
      // Tombstones accept either spelling so retired flags always get a clear error.
      case OPT_WEAKENING_ATTEMPT_MS:
      case OPT_WEAKENING_TOTAL_MS:
        error (EXIT_CODE_ERROR,
               "Error: --%s was removed with extended weakening; use --weakening basic or off.\n",
               opt == OPT_WEAKENING_ATTEMPT_MS ? "weakening-attempt-ms" : "weakening-total-ms");
        break;
      case OPT_WEAKENING:
        if (std::string_view {optarg} == "basic")
          retval.weakening = weakening_mode::basic;
        else if (std::string_view {optarg} == "extended")
          error (EXIT_CODE_ERROR,
                 "Error: --weakening extended was removed; use --weakening basic or off.\n");
        else if (std::string_view {optarg} == "off")
          retval.weakening = weakening_mode::off;
        else
          error (EXIT_CODE_ERROR, "Error: --weakening expects basic or off.\n");
        break;
      case OPT_CANDIDATE_MODE:
        if (auto mode = acacia::parse_candidate_mode (optarg))
          retval.candidate = *mode;
        else
          error (EXIT_CODE_ERROR, "Error: --candidate-mode expects only or fallback.\n");
        break;
      case OPT_EQUIVARIANCE_BUDGET: {
        retval.equivariance_budget.reset ();
        retval.equivariance_budget_ns.reset ();
        if (case_insensitive_equals (optarg, "unbounded"))
          break;
        char* end = nullptr;
        errno = 0;
        const long double value = std::strtold (optarg, &end);
        const std::string_view unit {end};
        const long double scale = unit.empty () ? acacia::equivariance_budget::reference_ns
                                  : unit == "s" ? 1000000000.0L
                                                : 1000000.0L;
        const long double ns = value * scale;
        // -Ofast can remove isfinite/signbit checks; reject nonnumeric and negative spellings.
        const char* numeric = optarg;
        while (std::isspace (static_cast<unsigned char> (*numeric)))
          ++numeric;
        if (*numeric == '+')
          ++numeric;
        const bool numeric_start = (*numeric >= '0' && *numeric <= '9') || *numeric == '.';
        if (not numeric_start || errno || end == optarg || (value > 0 && ns < 1) ||
            (unit.empty ()
                 ? double (value) >= 1
                 : (unit != "s" && unit != "ms") || ns >= std::numeric_limits<uint64_t>::max ()))
          error (EXIT_CODE_ERROR,
                 "Error: --equivariance-budget expects 0 <= F < 1, nonnegative duration "
                 "in s or ms, or unbounded; negative zero is invalid and positive values "
                 "must allow at least 1 ns (fractions use a 5 s reference).\n");
        if (unit.empty ())
          retval.equivariance_budget = double (value);
        else
          retval.equivariance_budget_ns = uint64_t (ns);
        break;
      }
      case OPT_OBLIGATION_MEMORY_SHARE:
        if (std::string_view {optarg} == "equal")
          retval.obligation_memory_share = acacia::obligation::memory_share::equal;
        else if (std::string_view {optarg} == "alone")
          retval.obligation_memory_share = acacia::obligation::memory_share::alone;
        else
          error (EXIT_CODE_ERROR, "Error: --obligation-memory-share expects equal or alone.\n");
        break;
      case OPT_PARITY_MEMORY_SHARE:
        if (std::string_view {optarg} == "equal")
          retval.parity_memory_share = acacia::obligation::memory_share::equal;
        else if (std::string_view {optarg} == "headroom")
          retval.parity_memory_share = acacia::obligation::memory_share::headroom;
        else
          error (EXIT_CODE_ERROR, "Error: --parity-memory-share expects equal or headroom.\n");
        break;
      case OPT_BUDGET_SLOTS: {
        const std::string_view text (optarg);
        size_t value = 0;
        const auto parsed = std::from_chars (text.data (), text.data () + text.size (), value);
        if (parsed.ec != std::errc {} || parsed.ptr != text.data () + text.size () || value == 0)
          error (EXIT_CODE_ERROR, "Error: --budget-slots expects a positive integer.\n");
        retval.budget_slots = value;
        break;
      }
      case OPT_LIFT_MAX_PREDICATE_ARITY: {
        const std::string_view text (optarg);
        int value = 0;
        const auto parsed = std::from_chars (text.data (), text.data () + text.size (), value);
        if (parsed.ec != std::errc {} || parsed.ptr != text.data () + text.size () || value < 1)
          error (EXIT_CODE_ERROR,
                 "Error: --lift-max-predicate-arity expects an integer in 1..2147483647.\n");
        retval.lift_max_predicate_arity = value;
        break;
      }
      case OPT_R_PREPASS:
      case OPT_RESTRICTION_PREPASS:
      case OPT_EQUIVARIANCE: {
        const bool enabled = case_insensitive_equals (optarg, "on");
        if (!enabled && !case_insensitive_equals (optarg, "off"))
          error (EXIT_CODE_ERROR, "Error: --%s expects on or off.\n",
                 opt == OPT_R_PREPASS             ? "r-prepass"
                 : opt == OPT_RESTRICTION_PREPASS ? "restriction-prepass"
                                                  : "equivariance");
#if !ACACIA_ENABLE_EQUIVARIANT_SOLVER
        if (opt == OPT_EQUIVARIANCE && enabled)
          error (EXIT_CODE_ERROR,
                 "Error: --equivariance on requires a binary built with "
                 "-Dacacia_enable_equivariant_solver=true.\n");
#endif
        (opt == OPT_R_PREPASS             ? retval.r_prepass
         : opt == OPT_RESTRICTION_PREPASS ? retval.restriction_prepass
                                          : retval.equivariance) = enabled;
        break;
      }
      case OPT_ORACLE_LAYOUT: {
        const auto layout = acacia::parse_oracle_layout (optarg);
        if (!layout)
          error (EXIT_CODE_ERROR, "Error: --oracle-layout expects scan or grouped.\n");
        retval.oracle_layout = *layout;
        break;
      }
      case OPT_SPOT_FAST: process_arg_spot_fast (optarg, retval); break;
      case OPT_TRANSLATION_EFFORT: effort_values.emplace_back (optarg); break;
      case OPT_REAL_BACKEND:
        if (retval.arms.has_value ())
          error (EXIT_CODE_ERROR, "Error: --real-backend and --arms are mutually exclusive.\n");
        process_arg_game_backend (optarg, retval.real_backend, "real-backend");
        real_backend_specified = true;
        break;
      case OPT_UNREAL_BACKEND:
        if (retval.arms.has_value ())
          error (EXIT_CODE_ERROR, "Error: --unreal-backend and --arms are mutually exclusive.\n");
        process_arg_game_backend (optarg, retval.unreal_backend, "unreal-backend");
        unreal_backend_specified = true;
        break;
      case OPT_UNREAL_TRANSLATION_PREF:
        if (retval.arms.has_value ())
          error (EXIT_CODE_ERROR,
                 "Error: --unreal-translation-pref and --arms are mutually exclusive.\n");
        if (retval.real_strategies.has_value ())
          error (EXIT_CODE_ERROR,
                 "Error: -r and --unreal-translation-pref are mutually exclusive.\n");
        process_arg_unreal_translation_pref (optarg, retval);
        unreal_translation_pref_specified = true;
        break;
      case OPT_ARMS:
        if (retval.real_strategies.has_value ())
          error (EXIT_CODE_ERROR, "Error: --arms and -r are mutually exclusive.\n");
        if (retval.unreal_strategies.has_value ())
          error (EXIT_CODE_ERROR, "Error: --arms and -u are mutually exclusive.\n");
        if (unreal_translation_pref_specified)
          error (EXIT_CODE_ERROR,
                 "Error: --arms and --unreal-translation-pref are mutually exclusive.\n");
        if (real_backend_specified)
          error (EXIT_CODE_ERROR, "Error: --arms and --real-backend are mutually exclusive.\n");
        if (unreal_backend_specified)
          error (EXIT_CODE_ERROR, "Error: --arms and --unreal-backend are mutually exclusive.\n");
        process_arg_arms (optarg, retval);
        break;
      default: show_help (argv[0]); exit (EXIT_CODE_ERROR);
    }
  }

  if (retval.budget_slots && retval.synth_fname)
    error (EXIT_CODE_ERROR, "Error: --budget-slots is only supported in decision mode.\n");

  std::string_view default_arms = ACACIA_DEFAULT_ARMS;
#if defined(ACACIA_PORTFOLIO_TEST_HOOKS) && !defined(NDEBUG)
  if (const char* value = retval.budget_slots ? std::getenv ("ACACIA_TEST_DEFAULT_ARMS") : nullptr)
    default_arms = value;
#endif
  const auto preset_arms = [&] {
    auto parsed = parse_portfolio_arms (default_arms);
    if (parsed.error != portfolio_arm_parse_error::none)
      error (EXIT_CODE_ERROR,
             "Error: this build's acacia_default_arms is not valid --arms syntax (%s).\n",
             default_arms.data ());
    return std::move (parsed.arms);
  };

  // --unreal-translation-pref selects no arms by itself: it only overrides
  // primary_translation_pref, and has an effect only when -u also runs an
  // unreal child.  Given without -u it must not suppress the default
  // portfolio below -- unreal_strategies is what decides whether an unreal
  // child was actually requested, not whether this override was mentioned.
  const bool explicit_arms = retval.arms.has_value ();
  const bool build_default_arms =
      !explicit_arms && !retval.real_strategies && !retval.unreal_strategies;
  if (build_default_arms) {
    // A build may ship a portfolio of its own, because the best measured
    // configuration is an arm mix rather than a compile-time backend choice and
    // a shipped configuration has to be able to express one.  An empty string --
    // the default -- keeps the historical portfolio, so builds that say nothing
    // behave exactly as before.  A malformed value is a build error surfaced at
    // the first run rather than a silently different portfolio.
    if (default_arms.empty ()) {
      retval.real_strategies = default_real_strategies ();
      retval.unreal_strategies = default_unreal_strategies ();
      retval.primary_translation_pref = retval.real_strategies->front ();
    }
    else
      retval.arms = preset_arms ();
  }

  const auto filter_default_arms = [&] (std::vector<portfolio_arm>& arms,
                                        TRANSLATION_PREF_T primary, bool verbose) {
    if (retval.tlsf_specified && !retval.synth_fname)
      return;
    // Recurrence is decision-only; keep the default arm's existing synthesis route.
    if (retval.synth_fname)
      for (auto& arm : arms)
        if (arm.legacy && arm.legacy->provider == acacia::automaton_provider::closure_recurrence)
          arm.legacy->provider = acacia::automaton_provider::frozen_graph;
    const bool needed_real =
        std::ranges::any_of (arms, [] (const auto& arm) { return !arm.unreal || arm.both; });
    const bool needed_unreal =
        std::ranges::any_of (arms, [] (const auto& arm) { return arm.unreal || arm.both; });
    std::erase_if (arms, [&] (const portfolio_arm& arm) {
      if (arm.kind == portfolio_arm_kind::legacy || arm.kind == portfolio_arm_kind::obligation ||
          arm.kind == portfolio_arm_kind::parity)
        return false;
      if (verbose)
        std::cerr << "Skipping default arm " << arm.native_name ()
                  << (retval.synth_fname ? " during synthesis" : " without -T") << '\n';
      return true;
    });
    const bool has_real =
        std::ranges::any_of (arms, [] (const auto& arm) { return !arm.unreal || arm.both; });
    const bool has_unreal =
        std::ranges::any_of (arms, [] (const auto& arm) { return arm.unreal || arm.both; });
    if (needed_real && !has_real)
      for (auto preference : default_real_strategies ())
        arms.emplace_back (false, preference, UNREAL_X_FORMULA, retval.real_backend);
    if (needed_unreal && !has_unreal)
      for (auto strategy : default_unreal_strategies ())
        arms.emplace_back (true, primary, strategy, retval.unreal_backend);
  };
  if (build_default_arms && retval.arms)
    filter_default_arms (*retval.arms, retval.primary_translation_pref, retval.verbose_level != 0);

  if (retval.synth_fname.has_value ()) {
    const bool obligation_synthesis =
        retval.arms && std::ranges::any_of (*retval.arms, [] (const auto& arm) {
          return arm.kind == portfolio_arm_kind::obligation;
        });
    if (retval.arms && std::ranges::any_of (*retval.arms, [] (const auto& arm) {
          return arm.kind != portfolio_arm_kind::legacy &&
                 arm.kind != portfolio_arm_kind::obligation &&
                 arm.kind != portfolio_arm_kind::parity;
        }))
      error (EXIT_CODE_ERROR, "Error: native arms do not support -s controller synthesis.\n");
    if (obligation_synthesis) {
      const bool ordinary = std::ranges::any_of (
          *retval.arms, [] (const auto& arm) { return arm.kind == portfolio_arm_kind::legacy; });
      const bool real = std::ranges::any_of (*retval.arms, [] (const auto& arm) {
        return arm.kind == portfolio_arm_kind::legacy && !arm.unreal;
      });
      // Synthesis must retain the ordinary route when the bounded helper declines,
      // including --arms both:obligation:spot alone.
      if (!real)
        retval.arms->emplace_back (false, default_real_strategies ().front (), UNREAL_X_FORMULA,
                                   acacia::game_backend::backward);
      if (!ordinary)
        for (auto strategy : default_unreal_strategies ())
          retval.arms->emplace_back (true, retval.primary_translation_pref, strategy,
                                     retval.unreal_backend);
    }
    const auto decision_only = [] (acacia::automaton_provider provider) {
      return acacia::is_closure_provider (provider) ||
             provider == acacia::automaton_provider::closure_recurrence;
    };
    const bool closure =
        decision_only (retval.real_provider) || decision_only (retval.unreal_provider) ||
        (retval.arms && std::ranges::any_of (*retval.arms, [&] (const auto& arm) {
           return arm.legacy && decision_only (arm.legacy->provider);
         }));
    if (closure)
      error (EXIT_CODE_ERROR, "Error: a closure provider does not support controller synthesis.\n");
    if (retval.arms.has_value ()) {
      bool kept_real_arm = false;
      std::erase_if (*retval.arms, [&kept_real_arm] (const portfolio_arm& arm) {
        if (arm.unreal || arm.kind == portfolio_arm_kind::obligation ||
            arm.kind == portfolio_arm_kind::parity)
          return false;
        if (not kept_real_arm) {
          kept_real_arm = true;
          return false;
        }
        return true;
      });
    }
    else if (retval.real_strategies.has_value () and retval.real_strategies->size () > 1) {
      retval.real_strategies->resize (1);
    }
  }

  // Keep the historical real-first, unreal-second launch order while giving
  // the executable one representation for both legacy selection and --arms.
  const auto append_legacy_arms = [&] (std::vector<portfolio_arm>& arms,
                                       const std::optional<std::vector<TRANSLATION_PREF_T>>& real,
                                       const std::optional<std::vector<UNREAL_X_T>>& unreal,
                                       TRANSLATION_PREF_T primary) {
    if (real)
      for (auto preference : *real)
        arms.emplace_back (false, preference, UNREAL_X_FORMULA, retval.real_backend);
    if (unreal)
      for (auto strategy : *unreal)
        arms.emplace_back (true, primary, strategy, retval.unreal_backend);
  };
  if (!retval.arms)
    append_legacy_arms (retval.arms.emplace (), retval.real_strategies, retval.unreal_strategies,
                        retval.primary_translation_pref);

  std::vector<portfolio_arm> reference_arms;
  const bool validate_reference = retval.budget_slots && !build_default_arms;
  if (validate_reference) {
    if (default_arms.empty ())
      append_legacy_arms (reference_arms, default_real_strategies (), default_unreal_strategies (),
                          ACACIA_TRANSLATION_PREF);
    else {
      reference_arms = preset_arms ();
      filter_default_arms (reference_arms,
                           unreal_translation_pref_specified ? retval.primary_translation_pref
                                                             : ACACIA_TRANSLATION_PREF,
                           false);
    }
  }
  bool reference_legacy = false;
  if (retval.budget_slots) {
    const auto& reference = build_default_arms ? *retval.arms : reference_arms;
    if (*retval.budget_slots != reference.size ())
      error (EXIT_CODE_ERROR, "Error: --budget-slots must equal the default worker count (%zu).\n",
             reference.size ());
    reference_legacy =
        std::ranges::contains (reference, portfolio_arm_kind::legacy, &portfolio_arm::kind);
    retval.budget_helper =
        std::ranges::contains (reference, portfolio_arm_kind::obligation, &portfolio_arm::kind);
    retval.budget_count =
        std::ranges::count (reference, portfolio_arm_kind::symcount, &portfolio_arm::kind);
  }

  const auto validate_arms = [&] (std::vector<portfolio_arm>& arms, bool explicit_selection) {
    for (auto& arm : arms) {
      if (arm.kind == portfolio_arm_kind::obligation) {
        if (explicit_selection)
          retval.obligation_explicit = true;
        continue;
      }
      if (arm.kind == portfolio_arm_kind::parity)
        continue;
      if (arm.kind != portfolio_arm_kind::legacy) {
        if (not retval.tlsf_specified)
          error (EXIT_CODE_ERROR, "Error: native arms require -T FILE.\n");
        continue;
      }
      // Validate default arms too, using the same compile-gate errors as explicit
      // backend requests. A provider selection never changes the backend.
      auto& legacy = *arm.legacy;
      process_arg_game_backend (acacia::game_backend_name (legacy.backend), legacy.backend,
                                "arms");
      if (!legacy.provider_explicit)
        legacy.provider = arm.unreal ? retval.unreal_provider : retval.real_provider;
      process_arg_provider (acacia::automaton_provider_name (legacy.provider), legacy.provider,
                            "arms");
      if (legacy.provider == acacia::automaton_provider::closure_recurrence) {
        const bool backward = !arm.unreal &&
                              legacy.translation_pref == spot::postprocessor::Small &&
                              legacy.backend == acacia::game_backend::backward;
        const bool sparse = legacy.backend == acacia::game_backend::spot_guarded_sparse &&
                            (!arm.unreal || legacy.unreal_x == UNREAL_X_FORMULA);
        if ((!backward && !sparse) || retval.synth_fname)
          error (EXIT_CODE_ERROR,
                 "Error: closure-recurrence requires real:small:backward or spot-guarded-sparse "
                 "(real or unreal:formula), decision only.\n");
      }
      else if (legacy.provider != acacia::automaton_provider::frozen_graph) {
        if (arm.unreal && legacy.unreal_x == UNREAL_X_AUTOMATON)
          error (EXIT_CODE_ERROR,
                 "Error: unsupported configuration: the automaton-unreal route must remain eager; "
                 "use frozen-graph or the formula-unreal route.\n");
        if (acacia::is_closure_provider (legacy.provider)) {
          if (legacy.backend != acacia::game_backend::spot_guarded_sparse)
            error (EXIT_CODE_ERROR, "Error: closure-buchi requires spot-guarded-sparse.\n");
        }
        else if (legacy.backend != acacia::game_backend::spot_guarded)
          error (EXIT_CODE_ERROR,
                 "Error: unsupported configuration: a Spot TAA provider requires --real-backend "
                 "spot-guarded "
                 "or the corresponding unreal/--arms selection.\n");
      }
    }

    for (size_t i = 0; i < arms.size (); ++i)
      for (size_t j = 0; j < i; ++j)
        if (arms[i] == arms[j])
          error (EXIT_CODE_ERROR, "Error: duplicate arm after provider selection.\n");
  };
  validate_arms (*retval.arms, explicit_arms);
  if (validate_reference)
    validate_arms (reference_arms, false);

  // Select the entire source before parsing so runtime values never inherit build overrides.
  // Both sources are validated here, once the effective portfolio/providers are known.
  const bool build_default_effort = effort_values.empty ();
  const char* effort_option = build_default_effort ? "acacia_default_translation_effort"
                                                  : "--translation-effort";
  if (build_default_effort)
    effort_values.emplace_back (ACACIA_DEFAULT_TRANSLATION_EFFORT);
  std::vector<std::pair<std::string, spot::postprocessor::optimization_level>> effort_overrides;
  for (const auto& effort_value : effort_values) {
    std::istringstream entries (effort_value);
    std::string entry;
    bool default_seen = false;
    if (effort_value.empty () || effort_value.back () == ',')
      error (EXIT_CODE_ERROR, "Error: %s expects high, medium or low, or ARM=LEVEL entries.\n",
             effort_option);
    while (std::getline (entries, entry, ',')) {
      const auto equal = entry.find ('=');
      const auto value = entry.substr (equal == std::string::npos ? 0 : equal + 1);
      spot::postprocessor::optimization_level effort;
      if (value == "high")
        effort = spot::postprocessor::High;
      else if (value == "medium")
        effort = spot::postprocessor::Medium;
      else if (value == "low")
        effort = spot::postprocessor::Low;
      else
        error (EXIT_CODE_ERROR, "Error: %s expects high, medium or low; got '%s'.\n",
               effort_option, value.c_str ());
      if (equal == std::string::npos) {
        if (default_seen)
          error (EXIT_CODE_ERROR, "Error: %s expects high, medium or low "
                                 "as one default, plus ARM=LEVEL overrides.\n",
                 effort_option);
        default_seen = true;
        retval.translation_effort = effort;
      }
      else
        effort_overrides.emplace_back (entry.substr (0, equal), effort);
    }
  }
  auto& effort_arms = validate_reference ? reference_arms : *retval.arms;
  for (auto& arm : effort_arms)
    if (arm.legacy)
      arm.legacy->translation_effort = retval.translation_effort;
  const auto translates = [&] (const auto& legacy) {
    return legacy.provider == acacia::automaton_provider::frozen_graph ||
           (legacy.provider == acacia::automaton_provider::closure_recurrence &&
            retval.candidate == acacia::candidate_mode::fallback);
  };
  for (const auto& [name, effort] : effort_overrides) {
    portfolio_arm* match = nullptr;
    for (auto& arm : effort_arms) {
      if (!arm.legacy || (build_default_effort && !translates (*arm.legacy)))
        continue;
      const auto& legacy = *arm.legacy;
      const std::string base =
          std::string (arm.unreal ? "unreal:" : "real:") +
          (arm.unreal ? (legacy.unreal_x == UNREAL_X_FORMULA ? "formula" : "automaton")
                      : translation_pref_name (legacy.translation_pref)) +
          ":" + acacia::game_backend_name (legacy.backend);
      if (name != base && name != base + ":" + acacia::automaton_provider_name (legacy.provider))
        continue;
      if (match)
        error (EXIT_CODE_ERROR, "Error: ambiguous arm '%s' in %s; add :provider.\n", name.c_str (),
               effort_option);
      match = &arm;
    }
    if (!match) {
      if (build_default_effort)
        continue;
      error (EXIT_CODE_ERROR, "Error: unknown translation arm '%s' in %s.\n", name.c_str (),
             effort_option);
    }
    if (!translates (*match->legacy))
      error (EXIT_CODE_ERROR,
             "Error: arm '%s' in %s uses provider '%s', which does not use "
             "effort-aware translation.\n",
             name.c_str (), effort_option,
             acacia::automaton_provider_name (match->legacy->provider));
    match->legacy->translation_effort = effort;
  }
  if (validate_reference) {
    for (auto& arm : *retval.arms) {
      const auto reference = std::ranges::find (reference_arms, arm);
      if (reference == reference_arms.end ())
        error (EXIT_CODE_ERROR,
               "Error: --budget-slots requires a subset of the default worker list.\n");
      if (arm.legacy)
        arm.legacy->translation_effort = reference->legacy->translation_effort;
    }
    if (retval.tlsf_specified && retval.restriction_prepass)
      for (bool unreal : {false, true}) {
        const auto selected = restriction_prepass_arm (*retval.arms, unreal);
        const auto reference = restriction_prepass_arm (reference_arms, unreal);
        if (selected && (!reference || *selected != *reference))
          error (EXIT_CODE_ERROR,
                 "Error: --budget-slots would move the restriction prepass to another %s arm.\n",
                 unreal ? "unreal" : "real");
      }
  }

  const bool selected_legacy =
      std::ranges::contains (*retval.arms, portfolio_arm_kind::legacy, &portfolio_arm::kind);
  if (retval.tlsf_specified && (selected_legacy || reference_legacy)) {
    if (retval.budget_slots) {
      const auto deadline = outer_deadline_ns ();
      if (deadline && acacia::phase_clock (CLOCK_MONOTONIC) >= deadline)
        error (EXIT_CODE_UNKNOWN, "{\"stage\":\"deadline\",\"status\":\"expired\"}\nUNKNOWN\n");
    }
    acacia::phase_scope conversion_phase ("legacy_parent", "frontend_conversion");
    try {
      retval.objective = acacia::tlsf_frontend::parse (retval.tlsf_source);
      retval.original_tlsf_prepared = true;
      retval.formula_specified = true;
      retval.inputs_specified = true;
      retval.outputs_specified = true;
    } catch (const std::exception& exception) {
      // The reference would use different counts for construction and RSS.
      if (reference_legacy)
        error (EXIT_CODE_ERROR, "Error: --budget-slots requires default TLSF preparation: %s\n",
               exception.what ());
      const bool has_native = std::ranges::any_of (*retval.arms, [] (const auto& arm) {
        return arm.kind != portfolio_arm_kind::legacy &&
               arm.kind != portfolio_arm_kind::obligation;
      });
      if (not has_native)
        error (EXIT_CODE_ERROR, "Error: TLSF conversion failed: %s\n", exception.what ());
      retval.legacy_available = false;
      std::cerr
          << "{\"arm\":\"legacy\",\"stage\":\"tlsf_conversion\",\"status\":\"unavailable\"}\n";
    }
  }
  if (not retval.tlsf_specified && retval.ltl_text.empty ())
    error (EXIT_CODE_ERROR,
           "Error: a formula or TLSF specification must be specified (-f, -F, or -T).\n");
  if (not retval.tlsf_specified && not retval.inputs_specified)
    error (EXIT_CODE_ERROR, "Error: inputs must be specified (-i).\n");
  if (not retval.tlsf_specified && not retval.outputs_specified)
    error (EXIT_CODE_ERROR, "Error: outputs must be specified (-o).\n");

  if (sgn_kmin.has_value ()) {
    if (*sgn_kmin > 0) {
      retval.opt_kmin = *sgn_kmin;
    }
    else {
      verb_do (2, vout << "Kmin is being corrected since it was not positive!\n");
      retval.opt_kmin = retval.opt_k;
    }
  }
  else if (sgn_k.has_value ()) {
    retval.opt_kmin = *sgn_k;
  }

  if (retval.opt_kmin > retval.opt_k or (retval.opt_kmin <= retval.opt_k and retval.opt_kinc == 0))
    error (EXIT_CODE_ERROR, "Error: incompatible values for K (%u), Kmin (%u), and Kinc (%u).\n",
           retval.opt_k, retval.opt_kmin, retval.opt_kinc);

  return retval;
}
