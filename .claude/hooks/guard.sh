#!/usr/bin/env bash
# PreToolUse hook: re-check a Bash command against the Bash(...) deny and ask rules in
# .claude/settings.json after undoing the usual rewordings (bash -c, git -C, '+main', -X delete).
# A guardrail for honest mistakes, not a security boundary. It never runs or expands the command,
# and lets through whatever it can't read: Claude Code's own rules still apply.
# Runs under macOS's bash 3.2.
set -o pipefail
export LC_ALL=C

command -v jq >/dev/null 2>&1 || exit 0
cmd=$(jq -r '.tool_input.command // empty' 2>/dev/null) || exit 0
[ -n "$cmd" ] || exit 0

# One "<deny|ask> <pattern>" line per rule, deny first, so the first match is the strictest.
rules=$(jq -r '.permissions | ("deny", "ask") as $k | .[$k][]? | strings | select(startswith("Bash("))
  | "\($k) \(ltrimstr("Bash(") | rtrimstr(")"))"' "${CLAUDE_PROJECT_DIR:-.}/.claude/settings.json" 2>/dev/null) || exit 0
kinds=() patterns=() programs=(gh) # gh: the releases check below is not a rule
while read -r kind pattern; do
  [ -n "$pattern" ] || continue
  kinds+=("$kind") patterns+=("$pattern") programs+=("${pattern%%[ :*]*}")
done <<<"$rules"

matches() { # command, rule pattern: as Claude Code matches it
  local p=$2
  [[ $p == *:\* ]] && p="${p%:\*} *" # the older spelling of a trailing " *"
  # shellcheck disable=SC2053 # $p is a pattern
  [[ $1 == $p ]] && return
  # shellcheck disable=SC2053
  [[ $p == *' *' && $1 == ${p% \*} ]] # a trailing " *" also matches the bare command
}

mentions_program() { # text: could a rule match it at all? Saves the slow steps for most commands.
  local plain=$1 p
  [[ $1 == *[\"\'\\]* ]] && plain=$(tr -d "\"'\\\\" <<<"$1")
  for p in "${programs[@]}"; do [[ $plain == *"$p"* ]] && return; done
  return 1
}

# Split a command at && || ; | & and newlines outside quotes. Each part ends in \036, and a newline
# inside quotes becomes \035, because xargs would give up on it.
split_parts() {
  awk '
    { s = s (NR > 1 ? "\n" : "") $0 }
    END {
      n = length(s); prev = "\n"
      for (i = 1; i <= n; i++) {
        c = substr(s, i, 1); nx = substr(s, i + 1, 1)
        if (c == "\\" && q != "\047") { c = (nx == "\n") ? " " : c nx; i++ }
        else if (q != "") { if (c == "\n") c = "\035"; else if (c == q) q = "" }
        else if (c == "\047" || c == "\"") q = c
        else if (c == "#" && prev ~ /[ \t\n;&|(]/) { while (i < n && substr(s, i + 1, 1) != "\n") i++; continue }
        else if (c == "&" && (nx == ">" || prev ~ /[<>]/)) { }  # a redirect: 2>&1, &>log
        else if (c ~ /[;|&\n]/) { printf "\036"; prev = c; continue }
        printf "%s", c; prev = c
      }
      printf "\036"
    }' <<<"$1"
}

w=() # the words of the part being judged
drop() { w=("${w[@]:$1}"); }
drop_options() { # letters of the options whose value is a separate word
  while [[ ${w[0]} == -?* ]]; do
    case ${w[0]} in
      --) drop 1; return ;;
      -["$1"]) drop 2 ;;
      *) drop 1 ;;
    esac
  done
}

ask=""
verdict() { # deny|ask, normalized part, original part, why
  local msg="guard: \"$2\" (from \"$3\") $4"
  msg=${msg//[$'\035\n']/ }
  if [ "$1" = deny ]; then echo "$msg" >&2; exit 2; fi
  ask=${ask:-$msg}
}

judge() { # command, the part it was unwrapped from (empty at the top level)
  local part
  while IFS= read -r -d $'\036' part; do judge_part "$part" "$2"; done < <(split_parts "$1")
}

judge_part() { # part, the part it was unwrapped from
  local part=$1 from=$2 words word inner="" flag value method="" norm i
  part=${part#"${part%%[![:space:]]*}"}; part=${part%"${part##*[![:space:]]}"}
  [ -n "$part" ] && mentions_program "$part" || return 0

  # xargs splits words and removes quotes without running anything; it fails on unbalanced quotes.
  words=$(xargs printf '%s\n' <<<"$part" 2>/dev/null) || return 0
  w=(); while IFS= read -r word; do w+=("$word"); done <<<"$words"

  # Leading assignments, env, sudo and the wrappers Claude Code strips; /usr/bin/git becomes git.
  while [ ${#w[@]} -gt 0 ]; do
    if [[ ${w[0]} =~ ^[A-Za-z_][A-Za-z0-9_]*\+?= ]]; then drop 1; continue; fi
    w[0]=${w[0]##*/}
    case ${w[0]} in
      command | builtin | noglob | nohup) drop 1 ;;
      env) drop 1; drop_options CPu ;;
      sudo) drop 1; drop_options CDghpRrTtUu ;;
      time) drop 1; drop_options p ;;
      nice) drop 1; drop_options n ;;
      stdbuf) drop 1; drop_options ioe ;;
      timeout) drop 1; drop_options ks; drop 1 ;;
      xargs) [[ ${w[1]} == -* ]] && break; drop 1 ;;
      *) break ;;
    esac
  done

  # Unwrap eval and a shell's -c string, one level deep, and judge what is inside.
  if [ -z "$from" ]; then
    case ${w[0]} in
      eval) inner="${w[*]:1}" ;;
      bash | sh | zsh)
        for ((i = 1; i < ${#w[@]}; i++)); do
          case ${w[i]} in
            --*) ;;
            -*c*) inner=${w[i + 1]}; break ;;
            [-+]*o) i=$((i + 1)) ;; # -o pipefail, -euo pipefail
            [-+]*) ;;
            *) break ;; # a script file
          esac
        done ;;
    esac
    if [ -n "$inner" ]; then judge "${inner//$'\035'/$'\n'}" "$part"; return 0; fi
  fi

  # Redirects, which Claude Code's rules ignore too: 2>&1, >log, > log.
  for ((i = 1; i < ${#w[@]}; i++)); do
    [[ ${w[i]} =~ ^[0-9\&]*[\<\>] ]] || continue
    word=1; [[ ${w[i]} == *[\<\>] ]] && word=2
    w=("${w[@]:0:i}" "${w[@]:i+word}"); i=$((i - 1))
  done

  # Global options, which sit between the program and the words a rule starts with.
  case ${w[0]} in
    git)
      drop 1
      while :; do
        case ${w[0]} in
          -C | -c | --git-dir | --work-tree) drop 2 ;;
          --git-dir=* | --work-tree=* | --no-pager) drop 1 ;;
          *) break ;;
        esac
      done
      w=(git "${w[@]}") ;;
    gh)
      for ((i = 1; i < ${#w[@]}; i++)); do
        case ${w[i]} in
          -R | --repo) w=("${w[@]:0:i}" "${w[@]:i+2}"); i=$((i - 1)) ;;
          --repo=*) w=("${w[@]:0:i}" "${w[@]:i+1}"); i=$((i - 1)) ;;
        esac
      done ;;
  esac

  # -Xdelete, -X delete and --method=delete all become "<flag> DELETE".
  for ((i = 1; i < ${#w[@]}; i++)); do
    case ${w[i]} in
      -X | --method) flag=${w[i]} value=${w[i + 1]} word=2 ;;
      -X*) flag=-X value=${w[i]#-X} word=1 ;;
      --method=*) flag=--method value=${w[i]#*=} word=1 ;;
      *) continue ;;
    esac
    value=$(tr '[:lower:]' '[:upper:]' <<<"$value")
    case $value in
      GET | HEAD | POST | PUT | PATCH | DELETE)
        w=("${w[@]:0:i}" "$flag" "$value" "${w[@]:i+word}"); method=$value; i=$((i + 1)) ;;
    esac
  done

  norm="${w[*]}"
  case "$method $norm" in
    "POST gh api "*/releases* | "PUT gh api "*/releases* | "PATCH gh api "*/releases* | "DELETE gh api "*/releases*)
      verdict deny "$norm" "${from:-$part}" "is a gh api write to releases" ;;
  esac
  # Claude Code has already judged a part that reads the same as it was written.
  [ -n "$from" ] || [ "$norm" != "$part" ] || return 0
  for i in "${!patterns[@]}"; do
    if matches "$norm" "${patterns[i]}"; then
      verdict "${kinds[i]}" "$norm" "${from:-$part}" "matches ${kinds[i]} rule Bash(${patterns[i]})"
      return 0
    fi
  done
}

mentions_program "$cmd" || exit 0
judge "$cmd" ""
[ -z "$ask" ] || jq -nc --arg reason "$ask" \
  '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "ask", permissionDecisionReason: $reason}}'
exit 0
