#!/usr/bin/env bash
# Weekly check for a newer template release. .github/workflows/template-update.yml runs it.
#
# When this repo is behind, it keeps one open issue that names the releases not taken yet, the date to
# take them by (two weeks after the oldest of them), what each one needs beyond the update, and their
# release notes (the template's tag messages). Once that date has passed, it comments on the issue,
# once per overdue release.
# Written by the repo template; refreshed by copier update.
#
# Needs: uv, git, jq, gh, and these variables:
#   GH_TOKEN, GITHUB_REPOSITORY, GITHUB_REPOSITORY_OWNER  set in the workflow
#   TEMPLATE_READ_TOKEN    contents:read on the template repo, only if that repo is private
#   TEMPLATE_UPDATE_TODAY  YYYY-MM-DD, for tests (default: today in UTC)
set -euo pipefail

TITLE="Repo template update available"
BOT="github-actions[bot]" # GITHUB_TOKEN's login. Nobody can register it: user names have no brackets.
DAYS=14
ANSWERS=.copier-answers.yml

# Only Copier and the template clone need this credential. Git reads the helper
# from the child process environment. The helper has no storage or erase operation.
template_token=${TEMPLATE_READ_TOKEN:-}
unset TEMPLATE_READ_TOKEN
template_read() (
  if [[ -n "$template_token" ]]; then
    export TEMPLATE_READ_TOKEN="$template_token" GIT_TERMINAL_PROMPT=0
    local i=${GIT_CONFIG_COUNT:-0}
    export "GIT_CONFIG_KEY_$i=credential.https://github.com.helper" "GIT_CONFIG_VALUE_$i="
    i=$((i + 1))
    # shellcheck disable=SC2016 # Git expands the variables only for a credential request.
    local helper='!f() { if [ "$1" = get ]; then printf "username=x-access-token\npassword=%s\n" "$TEMPLATE_READ_TOKEN"; fi; }; f'
    export "GIT_CONFIG_KEY_$i=credential.https://github.com.helper" "GIT_CONFIG_VALUE_$i=$helper"
    export GIT_CONFIG_COUNT=$((i + 1))
  fi
  "$@"
)

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

discover_releases() {
  # With JSON output, Copier exits 0 whether or not there is an update.
  rc=0
  status=$(UV_LOCKED=1 template_read uv run --no-build --project .copier copier check-update --output-format json) || rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "::error::copier check-update failed (rc=$rc). If the template repo is private, set the TEMPLATE_READ_TOKEN secret (see docs/SETUP.md)."
    exit "$rc"
  fi
  available=$(jq -er '.update_available | if type == "boolean" then tostring else error("invalid update status") end' <<<"$status")
  if [ "$available" = false ]; then
    echo "The template is up to date."
    exit 0
  fi

  # 1. The releases this repo hasn't taken, newest first. Prereleases are left out, as Copier does.
  current=$(sed -n 's/^_commit: *//p' "$ANSWERS")
  src=$(sed -n 's/^_src_path: *//p' "$ANSWERS")
  case "$src" in gh:*) src="https://github.com/${src#gh:}" ;; esac
  template_read git clone --quiet --bare --filter=tree:0 "$src" "$tmp/template.git"

  tag_field() { git -C "$tmp/template.git" for-each-ref --format="%($2)" "refs/tags/$1"; } # tag, field
  # shellcheck disable=SC2016 # the $names are jq's
  tags=$(git -C "$tmp/template.git" for-each-ref --format='%(refname:strip=2)' refs/tags |
    jq -nRr --arg current "$(jq -r .current_version <<<"$status")" '
      def numbers: split(".") | map(tonumber);
      ($current | split("+")[0]) as $version
      | ($version | capture("^(?<n>[0-9]+([.][0-9]+)*)").n | numbers) as $base
      | ($version | test("^[0-9.]+(a|b|rc)[0-9]")) as $prerelease
      | [inputs | select(test("^v?[0-9]+([.][0-9]+)*$")) | {tag: ., v: (ltrimstr("v") | numbers)}
         | select(.v > $base or ($prerelease and .v == $base))]
      | sort_by(.v) | reverse | .[].tag')
  if [ -z "$tags" ]; then
    echo "::error::Copier reports a template update, but $src has no release tag newer than $current."
    exit 1
  fi
  newest=$(head -n 1 <<<"$tags")
  oldest=$(tail -n 1 <<<"$tags")
  due=$(jq -nr --argjson tagged "$(tag_field "$oldest" creatordate:unix)" --argjson days "$DAYS" \
    '$tagged + $days * 86400 | strftime("%Y-%m-%d")')
}

render_issue() {
  # 2. The issue body. Tag messages go through files and printf only, never into a command line.
  # They follow a form: an "Action needed: " line, which is "none" when the update is enough.
  : >"$tmp/actions"
  : >"$tmp/notes"
  while IFS= read -r tag; do
    subject=$(tag_field "$tag" contents:subject)
    body=$(tag_field "$tag" contents:body) # without the signature, which plain `contents` includes
    action=$(sed -n 's/^Action needed: *//p' <<<"$body")
    case "$action" in
      none) ;;
      "") printf -- '- %s: not stated, read its notes\n' "$tag" >>"$tmp/actions" ;;
      *) while IFS= read -r line; do printf -- '- %s: %s\n' "$tag" "$line"; done <<<"$action" >>"$tmp/actions" ;;
    esac
    case "$subject" in "$tag"*) ;; *) subject="$tag: $subject" ;; esac
    printf '\n## %s\n\n%s\n' "$subject" "$body" >>"$tmp/notes"
  done <<<"$tags"

  {
    printf 'This repo is on template %s. The newest release is %s.\n\n' "$current" "$newest"
    printf "**Take it by %s**, two weeks after %s, the oldest release this repo hasn't taken.\n\n" "$due" "$oldest"
    if [ -s "$tmp/actions" ]; then
      printf '**Action needed beyond the update:**\n'
      cat "$tmp/actions"
    else
      printf '**Action needed beyond the update:** none\n'
    fi
    # shellcheck disable=SC2016 # the backticks are Markdown
    printf '\nTo update, use the `repo-template-update` skill, or run\n`uv run --no-build --project .copier copier update --trust`, review the diff and open a PR.\n'
    cat "$tmp/notes"
  } >"$tmp/body.md"
}

read_issue() {
  # Ignore issues opened by strangers, even when the title matches.
  gh api --paginate "repos/$GITHUB_REPOSITORY/issues?state=open&per_page=100" | jq -s --arg title "$TITLE" \
    --arg bot "$BOT" --arg owner "$GITHUB_REPOSITORY_OWNER" 'add // [] | map(select(.title == $title
      and (has("pull_request") | not) and (.user.login == $bot or .user.login == $owner))) | min_by(.number)' >"$tmp/issue.json"
  number=$(jq -r '.number // empty' "$tmp/issue.json")
  # The issue is assigned to the repo's owner, so its comments notify them even if they don't watch the
  # repo. An organization can't be assigned, so in an org's repo the issue stays unassigned.
  owner_is_user=$(gh api "repos/$GITHUB_REPOSITORY" | jq -r '.owner.type == "User"')
  assigned=$(jq -r --arg owner "$GITHUB_REPOSITORY_OWNER" '.assignees // [] | any(.login == $owner)' "$tmp/issue.json")
}

# Finish the reads before writing anything. A failed comment lookup must not
# leave a partially updated issue. Only the bot's own markers count.
plan_issue() {
  local today told
  change=none
  if [ -z "$number" ]; then
    change=create
  elif [ "$(jq -r '.body // ""' "$tmp/issue.json" | tr -d '\r')" != "$(tr -d '\r' <"$tmp/body.md")" ]; then
    change=edit
  fi
  notify=false
  today=${TEMPLATE_UPDATE_TODAY:-$(date -u +%Y-%m-%d)}
  if [[ "$today" > "$due" ]]; then
    marker="<!-- template-update-check: $oldest is overdue -->"
    told=false
    if [ -n "$number" ]; then
      told=$(gh api --paginate "repos/$GITHUB_REPOSITORY/issues/$number/comments?per_page=100" | jq -s --arg bot "$BOT" \
        --arg marker "$marker" 'add // [] | any(.user.login == $bot and (.body // "" | contains($marker)))')
    fi
    if [ "$told" != true ]; then notify=true; fi
  fi
}

apply_issue() {
  local assign url
  if [ "$change" = create ]; then
    assign=()
    if [ "$owner_is_user" = true ]; then assign=(--assignee "$GITHUB_REPOSITORY_OWNER"); fi
    url=$(gh issue create -R "$GITHUB_REPOSITORY" --title "$TITLE" --body-file "$tmp/body.md" ${assign[@]+"${assign[@]}"})
    number=${url##*/}
    assigned=$owner_is_user
    echo "Opened $url"
  elif [ "$change" = edit ]; then
    gh issue edit "$number" -R "$GITHUB_REPOSITORY" --body-file "$tmp/body.md"
  fi
  if [ "$notify" = true ]; then
    if [ "$owner_is_user" = true ] && [ "$assigned" != true ]; then
      gh issue edit "$number" -R "$GITHUB_REPOSITORY" --add-assignee "$GITHUB_REPOSITORY_OWNER"
    fi
    printf 'The update to %s was due on %s.\n\n%s\n' "$oldest" "$due" "$marker" >"$tmp/comment.md"
    gh issue comment "$number" -R "$GITHUB_REPOSITORY" --body-file "$tmp/comment.md"
  fi
}

discover_releases
render_issue
read_issue
plan_issue
apply_issue
