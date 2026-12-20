"""Simulate a controller by staying inside a bounded winning region.

At each step, choose environment inputs and a controller output. The script
shows which outputs keep the successor in the winning region. If you choose
another output, it tries larger bounds up to MAX_K. Failure to recover at
those bounds does not prove the LTL specification unrealizable.

Run from the repository root after setting the Python module path:
    python3 python_examples/example_simulate.py auto

Omit auto to choose inputs and outputs interactively.
"""
import itertools
import sys

import acacia_boomslang as ab


# -------------------------- configuration --------------------------

INITIAL_K = 2
K_STEP    = 3        # how much to grow k when the play escapes the winreg
MAX_K     = 30       # give up at this point
MAX_STEPS = 8        # auto-mode step budget

SPEC = "!((G (F (req))) -> (G (F (grant))))"   # negated: UCB for bad plays
INPUTS  = ["req"]
OUTPUTS = ["grant"]


# -------------------------- helpers --------------------------

def vec_to_list(v):
    """Copy a vector_wrapper into a plain Python list of ints."""
    return [v[i] for i in range(len(v))]


def all_assignments(aps):
    """Yield every boolean assignment of `aps` as (true_list, false_list)."""
    for bits in itertools.product([False, True], repeat=len(aps)):
        t = [a for a, b in zip(aps, bits) if b]
        f = [a for a, b in zip(aps, bits) if not b]
        yield t, f


def label(true_aps, false_aps):
    if not true_aps and not false_aps:
        return "tt"
    ts = [f"{a}" for a in true_aps]
    fs = [f"!{a}" for a in false_aps]
    return " & ".join(ts + fs) if ts or fs else "tt"


def solve(game, k):
    """Solve at a fixed bound.  Returns GameResult."""
    ab.preprocess_aut_standard(game, k_max=k)
    ab.set_bool_thresh_no_bool_states(game, k_max=k)
    return ab.solve_acacia_safety_game(
        game, k_max=k, k_min=k, k_inc=1)


def classify_outputs(game, v, true_inputs, false_inputs, winreg, k_cap):
    """Split every output assignment into (winning, losing, successor)."""
    winning, losing = [], []
    for t_out, f_out in all_assignments(OUTPUTS):
        s = ab.successor(
            game, v,
            ab.StringVector(true_inputs + t_out),
            ab.StringVector(false_inputs + f_out),
            k_cap)
        if winreg.contains(s):
            winning.append((t_out, f_out, s))
        else:
            losing.append((t_out, f_out, s))
    return winning, losing


def replay_prefix(game, winreg, history):
    """Replay the letters from the initial state, or return None on escape."""
    v = ab.get_initial_state(game)
    if not winreg.contains(v):
        return None
    aps = [*ab.get_input_aps(game), *ab.get_output_aps(game)]
    k_cap = winreg.k()
    for true_inputs, true_outputs in history:
        true_aps = true_inputs + true_outputs
        false_aps = [a for a in aps if a not in true_aps]
        v = ab.successor(
            game, v, ab.StringVector(true_aps), ab.StringVector(false_aps), k_cap)
        if not winreg.contains(v):
            return None
    return v


def pick_output(winning, losing, interactive):
    """Ask the user (or autopick) for an output choice.

    Auto-mode picks a winning output at each step.
    Interactive mode also lets the user choose a losing output and try
    larger bounds. Exhausting those bounds does not prove unrealizability.
    """
    if not interactive:
        if winning:
            t, f, s = winning[0]
            print(f"[auto] picking winning output {label(t, f)}")
            return t, f, s
        # No winning output means the current state is already losing.
        t, f, s = losing[0]
        print(f"[auto] only losing outputs available, picking {label(t, f)}")
        return t, f, s

    print("  winning outputs:")
    for i, (t, f, _) in enumerate(winning):
        print(f"    [W{i}] {label(t, f)}")
    print("  losing outputs:")
    for i, (t, f, _) in enumerate(losing):
        print(f"    [L{i}] {label(t, f)}")
    while True:
        raw = input("  pick (e.g. W0 or L1, q to quit)> ").strip()
        if raw.lower() == "q":
            return None
        tag, idx = raw[0].upper(), int(raw[1:])
        src = winning if tag == "W" else losing
        if 0 <= idx < len(src):
            return src[idx]


# -------------------------- main loop --------------------------

def main(interactive):
    game = ab.create_twa(SPEC, INPUTS, OUTPUTS)
    n = ab.num_states(game)
    print(f"Built UCB with {n} states "
          f"(initial state = {ab.initial_state_number(game)}).")

    k = INITIAL_K
    result = solve(game, k)
    if not result.is_real():
        print(f"No winning region found up to k={k}; stopping. "
              "A larger bound may still succeed.")
        return 1

    winreg = result.get_winning_region()
    v = ab.get_initial_state(game)
    assert winreg.contains(v), "initial state is not in winning region — bug?"
    print(f"Solved at k={k}; winning region has {len(winreg)} maximal vectors.")

    history = []
    steps_taken = 0
    while True:
        steps_taken += 1
        if not interactive and steps_taken > MAX_STEPS:
            print(f"[auto] reached step budget ({MAX_STEPS}), stopping.")
            break

        print(f"\n-- step {steps_taken} --")
        print(f"  state vector: {vec_to_list(v)} (in winreg? {winreg.contains(v)})")

        # Environment input: pick the first assignment (auto) or ask the user.
        if interactive:
            raw = input(f"  environment input (true APs, subset of {INPUTS})> ").strip()
            true_inputs = [a for a in raw.split() if a in INPUTS]
        else:
            # Alternate req / !req each step to get some variation.
            true_inputs = INPUTS if steps_taken % 2 == 0 else []
        false_inputs = [a for a in INPUTS if a not in true_inputs]
        print(f"  input: {label(true_inputs, false_inputs)}")

        winning, losing = classify_outputs(
            game, v, true_inputs, false_inputs, winreg, k)

        pick = pick_output(winning, losing, interactive)
        if pick is None:
            break
        t_out, _, s = pick
        history.append((true_inputs, t_out))

        if winreg.contains(s):
            print(f"  -> successor {vec_to_list(s)} is winning, continuing.")
            v = s
            continue

        # Escape: try to grow the winning region.
        print(f"  -> successor {vec_to_list(s)} is NOT in winreg(k={k}).")
        new_k = k
        while new_k + K_STEP <= MAX_K:
            new_k += K_STEP
            print(f"     re-solving with k={new_k} ...")
            # Solve on a fresh game and replay from its initial vector:
            # a rank capped at the old k has lost information.
            game2 = ab.create_twa(SPEC, INPUTS, OUTPUTS)
            result2 = solve(game2, new_k)
            if not result2.is_real():
                continue
            winreg2 = result2.get_winning_region()
            s_new = replay_prefix(game2, winreg2, history)
            if s_new is not None:
                print(f"     now in winreg(k={new_k}) (size {len(winreg2)}); "
                      f"switching.")
                game, winreg, v, k = game2, winreg2, s_new, new_k
                break
        else:
            print(f"  escape permanent up to k={MAX_K}; stopping.")
            return 2

    print("\nSimulation finished.")
    return 0


if __name__ == "__main__":
    interactive = not (len(sys.argv) > 1 and sys.argv[1] == "auto")
    sys.exit(main(interactive))
