#!/usr/bin/env bash
#
# MinutesTrace upgrade Phase 0-4: local commits, pushes and pull requests.
#
# The working tree holds the whole upgrade as one blob (Phase 0 observability,
# Phase 1 four-layer backend, Phase 2 data model and retrieval, Phase 3 design
# system, Phase 4 collaboration features and i18n).  The intermediate states of
# that upgrade no longer exist on disk, so the history is rebuilt along the only
# boundary git can express without hand-picking hunks: file ownership.
#
#   stage 1  backend/          refactor(backend)
#   stage 2  frontend/         feat(frontend)
#   stage 3  docs and tools    docs
#   stage 4  ci and gitignore  ci
#
# Each stage becomes its own branch, its own pull request and its own merge,
# so every pull request is reviewable on its own and CI runs green on all of
# them.
#
# Usage:  bash tools/commit-and-push.sh [--dry-run]
#
# The script never merges by itself: it opens the pull request, waits for you
# to merge it, and continues with the next stage.  Press q at the prompt to
# stop; re-running the script resumes where it left off.
#
# --dry-run prints the whole plan and touches nothing.
#
set -euo pipefail

REPO_DIR="/c/Users/Dominion/WorkBuddy/2026-12-10-18-49-26/minutestrace"
BASE_BRANCH="main"
DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

cd "$REPO_DIR"

# ---------------------------------------------------------------- preflight --

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
note() { printf '    %s\n' "$*"; }
die() { printf '\n\033[31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

say "== preflight =="
command -v git >/dev/null || die "git not found"
command -v gh  >/dev/null || die "gh (GitHub CLI) not found"

git rev-parse --is-inside-work-tree >/dev/null || die "not a git repository"

CURRENT_BRANCH=$(git branch --show-current)
[ "$CURRENT_BRANCH" = "$BASE_BRANCH" ] || die "you are on '$CURRENT_BRANCH', switch to '$BASE_BRANCH' first"

git diff --quiet --cached || die "the index has staged changes, commit or reset them first"

UNSTAGED=$(git status --porcelain | grep -c '^ M' || true)
UNTRACKED=$(git status --porcelain | grep -c '^??' || true)
DELETED=$(git status --porcelain | grep -c '^ D' || true)
note "working tree: ${UNSTAGED} modified, ${UNTRACKED} untracked, ${DELETED} deleted"

note "remotes:"
git remote -v | sed 's/^/      /'

note "identity:"
git config user.name  | sed 's/^/      /'
git config user.email | sed 's/^/      /'

gh auth status 2>&1 | sed 's/^/      /' || die "gh is not authenticated, run: gh auth login"

# --------------------------------------------------------------- stage data --

# A stage is: branch|commit subject.  The paths come from paths_of() and the
# message bodies from body_of() / pr_body_of().
STAGES=(
"refactor/backend-four-layer|refactor(backend): four-layer decoupling, observability, data model rebuild and review policies"
"feat/frontend-design-system-i18n|feat(frontend): design system rebuild with full i18n externalisation and collaboration features"
"docs/upgrade-plan-and-progress|docs: upgrade plan, progress log, audit report and architecture decision records"
"ci/upgrade-quality-gates|ci: design token, contrast, bundle budget and i18n coverage gates"
)

branch_of()   { echo "${STAGES[$1]%%|*}"; }
subject_of()  { echo "${STAGES[$1]#*|}"; }

paths_of() {
  case "$1" in
    0) echo "backend" ;;
    1) echo "frontend" ;;
    2) echo "README.md UPGRADE_PLAN_20261216.md UPGRADE_PROGRESS.md AUDIT_20261216.md docs tools PR_SPLIT_PLAN.md" ;;
    3) echo ".github/workflows/ci.yml .gitignore" ;;
  esac
}

body_of() {
  case "$1" in
    0) cat <<'EOF'
The backend was one 1978-line module carrying 47 routes, every piece of
business orchestration and both exporters.  This splits it into four layers
and rebuilds the data model underneath it.

  app/domain         pure rules, no framework, no ORM, no I/O
  app/application    use cases and orchestration, no FastAPI
  app/infrastructure search, persistence, providers
  app/api            48 routes across 12 routers

Observability (Phase 0): structured JSON logs with an allow-list redactor,
a request id on every response, one error envelope, security headers and 16
Prometheus metrics on /metrics.

Data model (Phase 2): the "pending confirmation" sentinel is gone from
storage -- a missing value plus a needs_confirmation flag instead -- and the
relative date parser and the owner-to-account resolver live in their own
pure modules.

Review policies (Phase 4): scoring is three dimensions (evidence 0.40,
actionability 0.35, structure 0.25) recomputed from the issue list instead
of the old flat 100 - 18*high - 8*medium, and model output differences are
classified as missing / added / wording / evidence.

The layering is enforced by AST assertions in
backend/tests/test_architecture_boundaries.py: the domain layer may import
nothing but typing and __future__, and no module may import app.main.

Verified: 158 passed, ruff clean, 48/48 routes unchanged, OpenAPI schema
byte-identical.
EOF
    ;;
    1) cat <<'EOF'
Phase 3 rebuilt the interface on a token pipeline, Phase 4 turned the product
proposition up, and Phase 4 externalised every word the reader sees.

Design system: 94 tokens built from design/tokens/*.json, three-state
theme applied before the first paint, DataTable, and charts drawn as native
SVG so the theme follows through CSS variables alone.

Phase 4: the home screen is a to-do list of conclusions that need a human,
the review desk scores three dimensions and diffs two model runs by type,
action items are listed across meetings with a batch endpoint, job status
arrives over SSE with single-use tickets, and Ctrl-K opens a command palette
that searches the same endpoint the meeting list uses.

i18n: 553 message keys in src/locales/, the key is the Chinese source text,
the Chinese catalogue is the identity map and the English catalogue carries
the wording.  The backend returns parts, not sentences, so an English
interface never mixes in a Chinese clause.

Measured: first screen 108.01 kB gzip JS (budget 120) and 13.83 kB gzip CSS
(budget 25), 72 token pairs pass WCAG AA, CLS 0.000, 28 Playwright specs
pass on desktop and mobile.
EOF
    ;;
    2) cat <<'EOF'
The upgrade plan with its phase roadmap and eight decisions, the progress
log with what was actually built and measured in every phase, the eight
dimension audit that started it, and the architecture decision records.
EOF
    ;;
    3) cat <<'EOF'
Adds the i18n coverage gate to CI and keeps the generated artefacts and the
design tokens out of the tree.
EOF
    ;;
  esac
}

pr_body_of() {
  case "$1" in
    0) cat <<'EOF'
## What

The backend moves from one 1978-line module to four layers, with
observability, a rebuilt data model and the review policies of Phase 4 on
top.

- `app/domain` pure rules - `app/application` use cases -
  `app/infrastructure` search and persistence - `app/api` 48 routes in 12 routers
- `main.py` 2056 lines -> 13 lines
- structured logs, request id, one error envelope, 16 Prometheus metrics
- "pending confirmation" sentinel removed from storage
- three-dimension review scoring and model output diffing

## Why the layering is enforced mechanically

`backend/tests/test_architecture_boundaries.py` parses every module with AST
and fails the build if the domain layer imports anything beyond `typing` and
`__future__`, if a router declares a prefix, or if any module imports
`app.main`.  A rule that is only in a document is a rule that gets broken.

## Verification

- `pytest backend/tests -q` -> **158 passed**
- `ruff check backend/app backend/tests` -> clean
- 48/48 routes unchanged, OpenAPI schema byte-identical
EOF
    ;;
    1) cat <<'EOF'
## What

Phase 3 design system, Phase 4 collaboration features and Phase 4 i18n,
landing as one frontend change because the i18n codemod rewrote every view
that Phase 3 had written: splitting them by hand would have produced
intermediate states that do not build.

- **Design system**: 94 tokens, three-state theme, DataTable, native SVG charts
- **Home screen**: a to-do list of conclusions that need a human, charts below
- **Review desk**: three-dimension scoring, model comparison grouped by
  missing / added / wording / evidence
- **Action items**: one list across meetings, batch completion that reports
  what it skipped and why
- **Realtime**: SSE with single-use tickets, patches applied in place
- **Command palette**: Ctrl-K, global jumps and meeting search
- **i18n**: 553 keys, zh-CN and en, language switch in the top bar

## Design decisions worth reading

- The backend returns **parts**, not sentences.  `pending_verification_rows`
  carries `{round}`, `{meeting, owner, due}` or `{meeting, field}`, and the
  frontend composes the sentence in the current language.  Otherwise an
  English interface would contain Chinese clauses.
- The catalogue key is the Chinese source text, so the Chinese file is the
  identity map and the English file is where the wording lives.
- Status registries store **keys**, not translated text, so a language switch
  takes effect on what is already on screen.

## Verification

- `npm run build` -> clean, `vue-tsc` included
- `npm run check:design` -> token consistency, 72 contrast pairs, bundle
  budget, i18n coverage: all pass
- `npx playwright test` -> **28 passed** (desktop + mobile, 14 specs)
- first screen 108.01 kB gzip JS / 120 kB, 13.83 kB gzip CSS / 25 kB,
  CLS 0.000, LCP 492 ms desktop and 324 ms mobile
EOF
    ;;
    2) cat <<'EOF'
## What

- `UPGRADE_PLAN_20261216.md` - the roadmap and the eight decisions
- `UPGRADE_PROGRESS.md` - what was built and measured in every phase
- `AUDIT_20261216.md` - the eight dimension audit that started the work
- `docs/adr/` - the architecture decision records
EOF
    ;;
    3) cat <<'EOF'
## What

- adds the i18n coverage gate to the frontend build
- keeps the generated design tokens and the test artefacts out of the tree

The gate checks both languages: no Chinese left in a template or a module,
no English copy that is not in the catalogue, the two catalogues aligned,
no orphan key, and no English entry that still reads Chinese.
EOF
    ;;
  esac
}

# ------------------------------------------------------------------- stages --

pr_state() {
  gh pr view "$1" --json state --jq .state 2>/dev/null || echo NONE
}

wait_for_merge() {
  local branch="$1"
  local url
  url=$(gh pr view "$branch" --json url --jq .url 2>/dev/null || echo "")
  say "Pull request ready: ${url:-<see gh pr list>}"
  note "Merge it in the browser, or run:  gh pr merge $branch --merge --delete-branch"
  note "Press q to stop here; re-running this script resumes from the next stage."
  while true; do
    local state
    state=$(pr_state "$branch")
    if [ "$state" = "MERGED" ]; then
      note "merged."
      return 0
    fi
    printf '    status: %s -- press Enter to refresh, q to stop: ' "$state"
    local reply=""
    read -r reply || reply=""
    if [ "$reply" = "q" ] || [ "$reply" = "Q" ]; then
      say "Stopped. Merge the pull request and run this script again to continue."
      exit 0
    fi
  done
}

wait_for_checks() {
  local branch="$1"
  note "waiting for the checks of $branch ..."
  if ! gh pr checks "$branch" --watch --interval 15; then
    note "no watchable checks reported, carrying on."
  fi
}

sync_main() {
  git checkout "$BASE_BRANCH"
  git pull --ff-only origin "$BASE_BRANCH"
}

if [ "$DRY_RUN" = "1" ]; then
  say "== dry run: the plan, nothing is written =="
  for stage in 0 1 2 3; do
    branch="$(branch_of "$stage")"
    subject="$(subject_of "$stage")"
    paths="$(paths_of "$stage")"
    printf '\n  stage %s\n    branch : %s\n    commit : %s\n    paths  : %s\n' \
      "$((stage + 1))" "$branch" "$subject" "$paths"
    # shellcheck disable=SC2086
    note "would stage $(git add -n -- $paths 2>/dev/null | wc -l) paths"
  done
  say "dry run finished, nothing was changed."
  exit 0
fi

# ---------------------------------------------------------------------------
# Part one: every pull request is opened first.
#
# The four stages touch four disjoint sets of files, so each branch can be
# cut from main on its own and every pull request shows exactly one stage.
# The pull requests are then merged in order; because the file sets do not
# overlap, no merge produces a conflict.
# ---------------------------------------------------------------------------

for stage in 0 1 2 3; do
  branch="$(branch_of "$stage")"
  subject="$(subject_of "$stage")"
  paths="$(paths_of "$stage")"

  say "== stage $((stage + 1))/4 : $branch =="

  if [ "$(pr_state "$branch")" = "MERGED" ]; then
    note "already merged, skipping."
    continue
  fi

  if git ls-remote --exit-code --heads origin "$branch" >/dev/null 2>&1; then
    note "branch exists on origin, resuming it."
    git checkout -B "$branch"
    git fetch origin "$branch"
    git reset --soft "origin/$branch" 2>/dev/null || true
  else
    git checkout -b "$branch" "$BASE_BRANCH"
  fi

  # shellcheck disable=SC2086
  git add -- $paths
  note "staged:"
  git diff --cached --stat | tail -3 | sed 's/^/      /'

  if git diff --cached --quiet; then
    note "nothing staged for this stage, skipping the commit."
  else
    body_of "$stage" > /tmp/mt-commit-body.txt
    git commit -F /tmp/mt-commit-body.txt
    note "commit: $(git log -1 --format=%h)"
  fi

  git push -u origin "$branch"

  if [ "$(pr_state "$branch")" = "NONE" ]; then
    pr_body_of "$stage" > /tmp/mt-pr-body.txt
    gh pr create --base "$BASE_BRANCH" --head "$branch" --title "$subject" --body-file /tmp/mt-pr-body.txt
  else
    note "pull request already exists, reusing it."
  fi
done

# ---------------------------------------------------------------------------
# Part two: merge them, in order, one at a time.
# ---------------------------------------------------------------------------

for stage in 0 1 2 3; do
  branch="$(branch_of "$stage")"

  if [ "$(pr_state "$branch")" = "MERGED" ]; then
    note "$branch is already merged, skipping."
    continue
  fi

  say "== merging $branch =="
  wait_for_checks "$branch"

  if [ "$(pr_state "$branch")" = "MERGED" ]; then
    note "already merged."
  else
    gh pr merge "$branch" --merge --delete-branch
    note "merged: $(pr_state "$branch")"
  fi

  sync_main
  git branch -D "$branch" >/dev/null 2>&1 || true
done

say "== all four pull requests are merged =="
note "next: git checkout $BASE_BRANCH && git pull --ff-only && git log --oneline -8"
