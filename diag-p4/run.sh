#!/usr/bin/env bash
# usage: run.sh <acacia-binary> <dir-of-tlsf>
bin=$1; dir=$2
arms="unreal:formula:spot-guarded-sparse:closure-recurrence both:parity:oxidd both:parity:spot both:obligation:spot"
for f in "$dir"/*.tlsf; do
  for arm in $arms; do
    timeout 30 "$bin" --arms "$arm" -T "$f" > out.txt 2>&1
    rc=$?
    printf 'DIAG %s | %s | rc=%s | %s\n' "$(basename "$f")" "$arm" "$rc" "$(tail -n 3 out.txt | tr '\n' ' ' | cut -c1-200)"
  done
done
