#!/usr/bin/env bash
# Create the GitHub repo (if needed) and apply this repo's GitHub settings, or check them for drift.
#
#   ./scripts/bootstrap-github.sh --dry-run             # print what would happen
#   ./scripts/bootstrap-github.sh                       # do it (idempotent: safe to re-run)
#   ./scripts/bootstrap-github.sh --check [owner/repo]  # read-only: report drift, exit 1 if any
#
# What to set is in .github/settings-requirements.json and .github/secret-requirements.json, both
# written by the repo template (ADR 0003 and ADR 0005 there). This script only applies or checks them;
# the repo-github-setup audit runs --check.
# Needs: gh (authenticated as ZeleMate or an org admin), git, jq.
set -euo pipefail

OWNER="ZeleMate"
REPO="miniharness"
VISIBILITY="public"
# Single-quoted, so a backtick or $ in the description stays text.
# shellcheck disable=SC2016
DESCRIPTION='A tiny agent harness built from scratch to learn design patterns'
ANSWERS=".copier-answers.yml"
SETTINGS=.github/settings-requirements.json
SECRETS=.github/secret-requirements.json

MODE=apply
case "${1:-}" in
  "") ;;
  --dry-run) MODE=dry-run ;;
  --check) MODE=check ;;
  *) echo "usage: $0 [--dry-run | --check [owner/repo]]" >&2; exit 2 ;;
esac
FULL="$OWNER/$REPO"
if [ "$MODE" = check ] && [ -n "${2:-}" ]; then FULL=$2; fi

cd "$(dirname "$0")/.."
command -v jq >/dev/null || { echo "Needs jq (brew install jq, or apt-get install jq)."; exit 2; }
[ -f "$SETTINGS" ] || { echo "No $SETTINGS: run copier update to get it."; exit 2; }
if [ "$MODE" != dry-run ]; then
  gh auth status >/dev/null 2>&1 || { echo "Run 'gh auth login' first."; exit 2; }
fi

drift=0
say()     { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
ok()      { printf '\033[32m  ✓ %s\033[0m\n' "$*"; }
warn()    { printf '\033[33m  ! %s\033[0m\n' "$*"; }
unknown() { printf '\033[33m  ? %s\033[0m\n' "$*"; }
# A requirement that isn't met: drift for the check, a warning for bootstrap.
unmet()   { if [ "$MODE" = check ]; then printf '\033[31m  DRIFT %s\033[0m\n' "$*"; drift=1; else warn "$*"; fi; }

# Run a command, or print it in dry-run mode. Failures are reported, not fatal.
run() {
  if [ "$MODE" = dry-run ]; then printf '  [dry-run] %s\n' "$*"; return 0; fi
  if out=$("$@" 2>&1); then ok "$*"; else warn "failed: $*"; printf '    %s\n' "$out" | head -5; fi
}

# ------------------------------------------------------------------ the GitHub port
# The only two functions that call the GitHub API for settings and secrets. The template's tests put
# a fake gh on PATH that serves recorded API responses; dry-run mode stands in for writes.
CACHE=$(mktemp -d)
trap 'rm -rf "$CACHE"' EXIT
GH_BODY=null
GH_STATUS=unreadable
# gh_read <endpoint>: sets GH_BODY to GitHub's answer (null when empty), and GH_STATUS to ok,
# missing (HTTP 404) or unreadable (anything else: permissions, plan, network). Answers are cached.
gh_read() {
  local c err
  c="$CACHE/$(printf '%s' "$1" | tr '/?&=' '____')"
  if [ -f "$c.status" ]; then GH_STATUS=$(cat "$c.status"); GH_BODY=$(cat "$c.body"); return 0; fi
  GH_BODY=null; GH_STATUS=unreadable
  if [ "$MODE" != dry-run ]; then
    err="$c.err"
    if GH_BODY=$(gh api -H "Accept: application/vnd.github+json" -H "X-GitHub-Api-Version: 2022-11-28" "$1" 2>"$err"); then
      if [ -z "$GH_BODY" ]; then
        GH_STATUS=ok; GH_BODY=null # e.g. Dependabot alerts answers with HTTP 204
      elif jq -es 'length == 1' <<<"$GH_BODY" >/dev/null 2>&1; then
        GH_STATUS=ok
      else
        GH_BODY=null
      fi
    else
      GH_BODY=null
      if grep -q '(HTTP 404)' "$err"; then GH_STATUS=missing; fi
    fi
  fi
  printf '%s' "$GH_STATUS" >"$c.status"; printf '%s' "$GH_BODY" >"$c.body"
}
# gh_write <method> <endpoint> [json body] [label for the body]: makes the change, or prints it in
# dry-run mode. Failures are reported, not fatal, because some endpoints depend on plan or visibility.
gh_write() {
  local out args
  if [ "$MODE" = dry-run ]; then
    printf '  [dry-run] gh api -X %s %s%s\n' "$1" "$2" "${3:+ --input ${4:-$3}}"; return 0
  fi
  args=(-H "Accept: application/vnd.github+json" -H "X-GitHub-Api-Version: 2022-11-28" -X "$1" "$2")
  if [ -n "${3:-}" ]; then args+=(--input -); fi
  if out=$(gh api "${args[@]}" 2>&1 <<<"${3:-}"); then ok "$1 $2"; else warn "failed: $1 $2"; printf '    %s\n' "$out" | head -5; fi
}

# ------------------------------------------------------------------ requirements
# Keep the jq definitions separately testable in the template. The generated script is standalone.
JQ_LIB=$(cat <<'JQ'
# Embedded in bootstrap-github.sh. Compare only the fields in each requirement.
def path_join($p; $k): if $p == "" then $k else "\($p).\($k)" end;
def show: if type == "string" then . else tojson end;
def covers($w):
  if ($w | type) == "object" then
    type == "object" and (. as $g | all($w | to_entries[]; . as $e | $g | has($e.key) and (.[$e.key] | covers($e.value))))
  elif ($w | type) == "array" then
    type == "array" and (. as $g | all($w[]; . as $x | any($g[]; covers($x))))
  else . == $w end;
def misses($w; $p):
  if ($w | type) == "object" then
    if type != "object" then "unknown\t\($p): not in GitHub's answer"
    else . as $g | $w | to_entries[] | . as $e
      | if ($g | has($e.key)) then ($g[$e.key] | misses($e.value; path_join($p; $e.key)))
        else "unknown\t\(path_join($p; $e.key)): not in GitHub's answer" end
    end
  elif ($w | type) == "array" then
    if type != "array" then "drift\t\($p) = \(show) (want \($w | show))"
    else . as $g | $w[] | . as $x | select(any($g[]; covers($x)) | not) | "drift\t\($p) lacks \($x | show)" end
  elif . == $w then empty
  else "drift\t\($p) = \(show) (want \($w | show))" end;

# One verdict for a matching field, or a verdict per difference below it.
def verdicts($w):
  if ($w | length) == 0 then "ok\t"
  elif type != "object" then "unknown\tGitHub's answer has no fields"
  else . as $g | $w | to_entries[] | . as $e | [$g | misses({($e.key): $e.value}; "")]
    | if length > 0 then .[]
      else "ok\t\($e.key)" + ($g[$e.key] | if type == "object" or type == "array" then "" else " = \(tostring)" end) end
  end;

# GitHub returns either an array or a named array with a count. Only a readable
# collection can establish that an item is absent. Never guess which id to update.
def contains_keys($key): . as $item | all($key | keys[]; . as $k | $item | has($k));
def item_id($key):
  (if type == "array" then .
   elif type == "object" then [.[] | arrays]
     | if length == 1 then .[0] else error("expected one collection") end
   else error("not a collection") end)
  | if any(.[]; type != "object" or (.id | type) != "number" or (contains_keys($key) | not))
    then error("missing id or key") else . end
  | map(select(covers($key)))
  | if length > 1 then error("ambiguous key") else .[0].id // "" end;

def nonempty_string: type == "string" and length > 0;
def optional($key; valid): if has($key) then .[$key] | valid else true end;
def valid_setting:
  (.name | nonempty_string) and
  optional("unavailable"; nonempty_string) and
  (if has("endpoint") then
     (.endpoint | nonempty_string) and
     optional("method"; . == "POST" or . == "PUT" or . == "PATCH") and
     optional("body"; type == "object") and optional("body_file"; nonempty_string) and
     (has("body") and has("body_file") | not) and
     optional("expect"; type == "object") and
     optional("when"; type == "object" and length > 0 and all(.[]; type == "object")) and
     optional("key"; type == "object" and length > 0) and
     ((has("key") | not) or has("body") or has("body_file"))
   else (keys - ["name", "unavailable"] | length == 0) end);

# Slurp so an empty file or two concatenated JSON documents cannot pass.
def settings($repo):
  if length != 1 or (.[0].settings | type != "array" or length == 0)
  then error("expected a non-empty settings array") else .[0].settings[] end
  | if valid_setting then . else error("invalid setting: \(.name)") end
  | if .endpoint then .endpoint |= sub("[{]repo[}]"; $repo) else . end;
JQ
)
covers() { jq -e --argjson w "$2" "$JQ_LIB covers(\$w)" <<<"$1" >/dev/null; }
field() { jq -r --arg f "$2" '.[$f] // empty | if type == "string" then . else tojson end' <<<"$1"; }

# Resolve all inputs before any git or GitHub writes. Redirecting a loop from <(jq ...)
# would hide a parse error and let --check report NO DRIFT after reading no settings.
prepare_settings() {
  local entry file
  jq -ecs --arg repo "$FULL" "$JQ_LIB settings(\$repo)" "$SETTINGS" >"$CACHE/entries" || return 1
  while IFS= read -r entry; do
    file=$(field "$entry" body_file) || return 1
    if [ -n "$file" ]; then
      jq -ec --slurpfile body "$file" '
        if ($body | length) == 1 and ($body[0] | type == "object" and length > 0)
        then .body = $body[0] else error("invalid body file: \(.body_file)") end' <<<"$entry" || return 1
    else
      printf '%s\n' "$entry"
    fi
  done <"$CACHE/entries"
}

# A keyed setting (ruleset or branch policy) has the same lookup in apply and check.
# A missing collection can be created. An unreadable collection must never trigger a POST.
lookup_item() {
  ITEM_ID=""
  gh_read "$1"
  if [ "$GH_STATUS" = ok ]; then
    if ! ITEM_ID=$(jq -er --argjson key "$2" "$JQ_LIB item_id(\$key)" <<<"$GH_BODY" 2>/dev/null); then
      GH_STATUS=unreadable
    fi
  fi
}

apply_entry() {
  local e=$1 name ep method reason body key file
  name=$(field "$e" name); ep=$(field "$e" endpoint); method=$(field "$e" method); reason=$(field "$e" unavailable)
  if [ -n "$reason" ]; then say "$name"; warn "Skipped: $reason"; return 0; fi
  if [ -z "$ep" ] || [ -z "$method" ]; then return 0; fi # manual steps and check-only entries
  say "$name"
  body=$(field "$e" body); key=$(field "$e" key); file=$(field "$e" body_file)
  if [ -n "$key" ] && [ "$MODE" != dry-run ]; then
    lookup_item "$ep" "$key"
    if [ "$GH_STATUS" = unreadable ]; then warn "Skipped: could not read $ep"; return 0; fi
    if [ -n "$ITEM_ID" ]; then
      ep="$ep/$ITEM_ID"
      gh_read "$ep"
      # The item may have changed since we read the collection. Confirm its identity before PUT.
      if [ "$GH_STATUS" != ok ] || ! covers "$GH_BODY" "$key"; then
        warn "Skipped: could not confirm $key at $ep"; return 0
      fi
      if covers "$GH_BODY" "$body"; then ok "already set"; return 0; fi
      method=PUT
    fi
  fi
  gh_write "$method" "$ep" "$body" "$file"
}

check_entry() {
  local e=$1 name ep reason when wep wexp key kind text expect
  name=$(field "$e" name); ep=$(field "$e" endpoint); reason=$(field "$e" unavailable)
  if [ -n "$reason" ]; then say "$name"; unknown "unavailable: $reason"; return 0; fi
  if [ -z "$ep" ]; then say "$name"; unknown "the API can't show this: confirm by hand"; return 0; fi
  when=$(field "$e" when)
  if [ -n "$when" ]; then
    jq -r 'to_entries[] | [.key, (.value | tojson)] | @tsv' <<<"$when" >"$CACHE/when"
    while IFS=$'\t' read -r -u 4 wep wexp; do
      wep=${wep//\{repo\}/$FULL}
      gh_read "$wep"
      if [ "$GH_STATUS" != ok ]; then say "$name"; unknown "could not read $wep"; return 0; fi
      covers "$GH_BODY" "$wexp" || return 0
    done 4<"$CACHE/when"
  fi
  say "$name"
  key=$(field "$e" key)
  if [ -n "$key" ]; then
    lookup_item "$ep" "$key"
    case "$GH_STATUS" in
      ok) if [ -z "$ITEM_ID" ]; then unmet "missing: no item matching $key in $ep"; return 0; fi ;;
      missing) unmet "missing: $ep (HTTP 404)"; return 0 ;;
      *) unknown "could not read $ep (permissions or plan)"; return 0 ;;
    esac
    ep="$ep/$ITEM_ID"
  fi
  gh_read "$ep"
  case "$GH_STATUS" in
    missing) unmet "missing: $ep (HTTP 404)"; return 0 ;;
    unreadable) unknown "could not read $ep (permissions or plan)"; return 0 ;;
  esac
  expect=$(jq -c '.expect // .body // {}' <<<"$e")
  jq -r --argjson w "$expect" "$JQ_LIB verdicts(\$w)" <<<"$GH_BODY" >"$CACHE/verdicts"
  while IFS=$'\t' read -r -u 4 kind text; do
    case "$kind" in
      ok) ok "${text:-enabled}" ;;
      drift) unmet "$text" ;;
      *) unknown "$text" ;;
    esac
  done 4<"$CACHE/verdicts"
}


# ------------------------------------------------------------------ secrets
# TPL_PRIVATE: true, false or unknown: is the template repo (_src_path in the answers file) private?
TPL="" TPL_PRIVATE=""
template_private() {
  [ -z "$TPL_PRIVATE" ] || return 0
  TPL=$(sed -n 's/^_src_path: *//p' "$ANSWERS" 2>/dev/null | head -n 1 \
    | sed -E -e "s/^['\"]//" -e "s/['\"]\$//" -e 's#^gh:##' -e 's#^(https://|git@)github\.com[:/]##' -e 's#\.git$##')
  TPL_PRIVATE=unknown
  if grep -Eq '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$' <<<"$TPL"; then
    gh_read "repos/$TPL"
    # Not `.private // empty`: jq's // treats false as missing.
    case "$(jq -r '.private | tostring' <<<"$GH_BODY" 2>/dev/null)" in true) TPL_PRIVATE=true ;; false) TPL_PRIVATE=false ;; esac
  fi
}

# The Actions secrets in the secret requirements, each set or not needed. Names only, never values.
secrets_step() {
  local names name used_by waiver cond if_missing wf note or_disable
  say "Secrets the workflows need"
  if [ ! -f "$CACHE/actions" ]; then unknown "no $SECRETS: run copier update to get it"; return 0; fi
  if [ "$MODE" = dry-run ]; then
    jq -r '.secrets[] | select(.store == "actions") | "  [dry-run] check that \(.name) is set\(if .only_if == "template_private" then " (only if the template repo is private)" else "" end)"' "$CACHE/secrets"; return 0
  fi
  gh_read "repos/$FULL/actions/secrets?per_page=100"
  if [ "$GH_STATUS" != ok ]; then unknown "cannot list secrets (needs admin)"; return 0; fi
  if ! names=$(jq -r 'if (.secrets | type) == "array" and all(.secrets[]; (.name | type) == "string")
      then .secrets[].name else error("invalid secrets response") end' <<<"$GH_BODY" 2>/dev/null); then
    unknown "cannot list secrets (invalid response)"; return 0
  fi
  # One line per secret; "-" for an absent field, because read collapses empty tab-separated fields.
  # fd 3, so nothing in the loop can read the list.
  while IFS=$'\t' read -r -u 3 name used_by waiver cond if_missing; do
    note="" or_disable=""
    # A secret is needed only while the file that reads it is in the repo (a repo may delete a workflow).
    if [ "$used_by" != - ] && [ ! -e "$used_by" ]; then ok "$name is not needed: $used_by isn't in this repo"; continue; fi
    case "$waiver" in
      -) ;;
      workflow_disabled=*)
        wf=${waiver#workflow_disabled=}
        gh_read "repos/$FULL/actions/workflows/$wf"
        if [ "$(jq -r '.state // empty' <<<"$GH_BODY" 2>/dev/null)" = disabled_manually ]; then
          ok "$name is not needed: $wf is disabled (re-enable with: gh workflow enable $wf)"; continue
        fi
        or_disable=" or the workflow is disabled (gh workflow disable $wf)" ;;
      *) unknown "$name: unknown waiver '$waiver'"; continue ;;
    esac
    case "$cond" in
      -) ;;
      template_private)
        template_private
        case "$TPL_PRIVATE" in
          true) note=" (the template repo is private)" ;;
          false) ok "$name is not needed: the template repo is public"; continue ;;
          *) unknown "$name: could not tell whether the template repo '${TPL:-?}' is private; if it is, $name must be set"; continue ;;
        esac ;;
      *) unknown "$name: unknown condition '$cond'"; continue ;;
    esac
    if grep -Fqx -- "$name" <<<"$names"; then ok "$name is set"; else unmet "$name is not set$note: $if_missing until it is set (see docs/SETUP.md)$or_disable"; fi
  done 3<"$CACHE/actions"
}

# ------------------------------------------------------------------ preflight
if ! prepare_settings >"$CACHE/settings"; then
  echo "Invalid $SETTINGS or body file. Check the requirements before retrying." >&2; exit 2
fi
if [ -f "$SECRETS" ]; then
  if ! jq -es 'if length == 1 and (.[0].secrets | type == "array" and
      all(.[]; (.name | type == "string" and length > 0) and (.store | type == "string")))
      then .[0] else error("invalid secret requirements") end' "$SECRETS" >"$CACHE/secrets"; then
    echo "Invalid $SECRETS." >&2; exit 2
  fi
  jq -r '.secrets[] | select(.store == "actions")
    | [.name, (.used_by // "-"), ((.waived_if // {}) | to_entries | map("\(.key)=\(.value)") | join(",") | if . == "" then "-" else . end),
       (.only_if // "-"), (.if_missing // "-")] | @tsv' "$CACHE/secrets" >"$CACHE/actions" || exit 2
fi

# ------------------------------------------------------------------ check
if [ "$MODE" = check ]; then
  echo "Checking $FULL against $SETTINGS and $SECRETS"
  gh_read "repos/$FULL"
  if [ "$GH_STATUS" != ok ]; then unmet "repository $FULL does not exist or is not visible to you"; exit 1; fi
  while IFS= read -r -u 3 entry; do check_entry "$entry"; done 3<"$CACHE/settings"
  secrets_step
  echo
  if [ "$drift" = 0 ]; then echo "NO DRIFT"; exit 0; fi
  echo "DRIFT FOUND: re-run ./scripts/bootstrap-github.sh (dry run first; it is idempotent) or fix the items above"
  exit 1
fi

# ------------------------------------------------------------------ git + repo
say "Local git repository"
if [ ! -d .git ]; then
  run git init -b main
fi
if ! git rev-parse --verify HEAD >/dev/null 2>&1; then
  run git add -A
  run git commit -m "chore: initial commit from repo template"
else
  ok "already has commits"
fi

say "GitHub repository $FULL ($VISIBILITY)"
if gh repo view "$FULL" >/dev/null 2>&1; then
  ok "exists"
else
  run gh repo create "$FULL" "--$VISIBILITY" --description "$DESCRIPTION" --source . --remote origin --push
fi

# ------------------------------------------------------------------ settings and secrets
while IFS= read -r -u 3 entry; do apply_entry "$entry"; done 3<"$CACHE/settings"
secrets_step

# ------------------------------------------------------------------ manual steps
say "Done. Remaining manual steps (also in docs/SETUP.md):"
sed -n '/^## Manual steps/,$p' docs/SETUP.md | tail -n +2
