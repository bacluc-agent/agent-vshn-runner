# Proposal: run vshn/litellm auto-release from a fork (two-workflow split)

## Summary

This proposal answers [agent-vshn-todo#125](https://github.com/bacluc-agent/agent-vshn-todo/issues/125), which asks how the upstream [`auto-release.yaml`](https://github.com/vshn/litellm/blob/main/.github/workflows/auto-release.yaml) workflow in `vshn/litellm` could work from a fork. The requester's verbatim input:

> For the PR comment it only needs to fetch the tags of the upstream..so that should be possible. and for the auto tag this could be run on the upstream itself and thus use the secrets... It might need 2 workflows, but that would be fine.

The answer has two parts:

1. **PR comment / tag preview runs on the fork.** It only needs to read the upstream's public tags, which needs no secrets and no write access upstream. A small fork-side workflow computes the next version and upserts a preview comment on the fork PR.
2. **Auto-tag runs on the upstream.** Tag creation and workflow dispatch stay in `vshn/litellm`, where the `GITHUB_TOKEN` and the `prod` environment secret (`KUBECONFIG_PROD`) live. A fork cannot hold those secrets, so the privileged half must execute upstream.

The upstream action cannot be reused unchanged for the fork half (it reads tags from `github.context.repo`, i.e. the fork, and hard-requires a `pull_request` payload). The proposal therefore reimplements the minimal semver/comment/dispatch logic, aligned with the action's v1.3.1 behaviour, in three concrete workflow skeletons: **A** (fork preview), **B** (upstream unprivileged metadata producer), and **C** (upstream privileged auto-tag consumer). B + C are the two logical "upstream workflows"; A is the fork-side preview. See [§3](#3-design-decision-fork-model--trigger-choice) and [§9](#9-open-questions-for-maintainer-decision) for the "3 files vs. 2 workflows" transparency note.

This is a **design document only**. No production workflow files are added to this repository; the YAML in [§6](#6-concrete-workflow-skeletons-yaml) is illustrative and is not actionlinted as workflow code.

## 1. Problem / current upstream behavior

The upstream workflow [`vshn/litellm/.github/workflows/auto-release.yaml`](https://github.com/vshn/litellm/blob/main/.github/workflows/auto-release.yaml) currently:

- Triggers on `pull_request` with types `[synchronize, labeled, unlabeled, closed]`.
- Declares `contents`, `issues`, `pull-requests`, and `actions` as `write`.
- Runs a single job using [`projectsyn/pr-label-tag-action@796e1eaeafa4de313848e03bd5341d55a08a596d`](https://github.com/projectsyn/pr-label-tag-action/tree/796e1eaeafa4de313848e03bd5341d55a08a596d) (v1.3.1) with the singular input `trigger` set to the workflow **names** `Publish Helm Chart` and `Build and preview deployment to prod`.
- Does both jobs in one step: on `synchronize`/`labeled`/`unlabeled` it posts/updates a preview comment; on a merged `closed` event it creates the tag, dispatches the two workflows, and posts a "released" comment.

Action semantics that constrain a fork split (from the pinned source):

- `latestTag()` calls `repos.listTags` on `github.context.repo` and filters names matching `^v\d+\.\d+\.\d+$`, defaulting to `v0.0.0`. There is **no owner/repo override**, so running it in a fork would read the fork's tags, not the upstream's.
- The comment marker is `🛠️ _Auto tagging ` posted by `github-actions[bot]`.
- `main.ts` hard-requires a `pull_request` payload, so the action **cannot** be reused under `workflow_run` or `issue_comment`.
- The only credential is `github-token`, defaulting to `${{ github.token }}`.

The two dispatched workflows and their secret needs:

| Workflow name                          | File                                                                                               | Trigger input       | Secrets / permissions                                                                                 |
| -------------------------------------- | -------------------------------------------------------------------------------------------------- | ------------------- | ----------------------------------------------------------------------------------------------------- |
| `Publish Helm Chart`                   | [`helm-release.yml`](https://github.com/vshn/litellm/blob/main/.github/workflows/helm-release.yml) | `workflow_dispatch` | `secrets.GITHUB_TOKEN` to log in to and push `ghcr.io/${{ github.repository }}`                       |
| `Build and preview deployment to prod` | [`prod.yml`](https://github.com/vshn/litellm/blob/main/.github/workflows/prod.yml)                 | `workflow_dispatch` | `environment: prod` and `secrets.KUBECONFIG_PROD`; must run on the upstream to reach that environment |

Why a fork cannot simply run the existing workflow:

- Fork PRs receive a **read-only** `GITHUB_TOKEN` and **no repository secrets**.
- `pull_request` events fire on the **base** repository. A fork-side `pull_request` workflow only sees PRs opened _inside the fork_, not fork-to-upstream PRs.
- `workflow_run` is same-repository only: a fork workflow cannot trigger an upstream workflow, so the upstream needs its own unprivileged producer plus a privileged consumer.
- `repository_dispatch` from a fork would need a PAT the fork does not have.

Upstream tags are public, so the fork half needs no upstream secret: both `git ls-remote --tags https://github.com/vshn/litellm.git` and `gh api repos/vshn/litellm/tags` work unauthenticated (latest tag at time of writing: `v1.13.0`).

## 2. Requirements traceability

| Issue deliverable                    | Where addressed                                                                                                               |
| ------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------- |
| Fork PR-comment / tag preview        | [§4](#4-fork-side-preview-workflow-a), [§6 A](#a-fork-side-preview-fork-repo-no-secrets)                                      |
| Auto-tag stays upstream with secrets | [§5](#5-upstream-auto-tag-workflows-b--c), [§6 C](#c-upstream-privileged-auto-tag-consumer)                                   |
| Two-workflow split is acceptable     | [§3](#3-design-decision-fork-model--trigger-choice), [§9](#9-open-questions-for-maintainer-decision)                          |
| Concrete YAML skeletons              | [§6](#6-concrete-workflow-skeletons-yaml)                                                                                     |
| Event / permission design            | [§4](#4-fork-side-preview-workflow-a), [§5](#5-upstream-auto-tag-workflows-b--c), [§6](#6-concrete-workflow-skeletons-yaml)   |
| Fork fetches upstream tags           | [§4](#4-fork-side-preview-workflow-a), [§6 A](#a-fork-side-preview-fork-repo-no-secrets), [§8](#8-limits--assumptions--risks) |
| Fork ↔ upstream interaction          | [§7](#7-fork--upstream-interaction)                                                                                           |
| Limits / assumptions                 | [§8](#8-limits--assumptions--risks), [§9](#9-open-questions-for-maintainer-decision)                                          |

## 3. Design decision (fork model + trigger choice)

**Baseline assumption.** The fork hosts its own PRs (same-repo PRs opened inside the fork). Under that model a fork-side `pull_request` workflow has a token that can comment on the fork's PRs, and it can read the upstream's public tags. This is the model Workflow A implements.

**Chosen design.**

- **Workflow A (fork):** `pull_request` on the fork, read-only `contents`, `pull-requests: write` + `issues: write` for the comment. No checkout, no secrets. Reads upstream tags via the public API, computes the next `vX.Y.Z`, and upserts a preview comment with a distinct marker. It deliberately does **not** create tags or dispatch anything.
- **Workflow B (upstream):** `pull_request` on the upstream, `contents: read` only. Uploads PR metadata as an artifact. Unprivileged; the artifact is treated as untrusted input by C.
- **Workflow C (upstream):** `workflow_run` of B, with `contents`/`issues`/`pull-requests`/`actions: write`. Re-fetches authoritative PR state from the API, creates the tag idempotently, dispatches the two named workflows on `refs/tags/<next>`, and upserts the released/preview/unmerged comment using the upstream marker.

**Why `workflow_run` for the privileged half.** It keeps the privileged job on the upstream with upstream secrets, and it never checks out PR code. The unprivileged producer (B) runs on the untrusted `pull_request` event; the privileged consumer (C) runs afterwards on a trusted `workflow_run` event and re-fetches PR state from the API rather than trusting the artifact.

**Alternatives considered (documented, not defaulted):**

- **A1 — `pull_request_target` preview on the fork.** Would let a fork workflow comment on fork-to-upstream PRs, but it is default-blocked for public repos and unsafe if PR head is checked out. Not the default; would need an explicit policy decision and a no-checkout implementation.
- **A2 — `issue_comment` on-demand preview.** A maintainer comments a command on the PR to request a preview. Avoids automatic privileged triggers but requires a human step.
- **A3 — no fork preview.** Drop Workflow A entirely; rely only on the upstream preview comment from C. Simplest, but loses the fork-side preview the requester asked for.

For fork-to-upstream PRs specifically, the fork-side preview of step 2 in [§7](#7-fork--upstream-interaction) moves upstream per A1–A3; the baseline same-repo fork model is unaffected.

## 4. Fork-side preview (Workflow A)

- **Goal:** show contributors on fork PRs what version merging would release, using only public upstream data.
- **Trigger:** `pull_request` types `[opened, synchronize, reopened, labeled, unlabeled]` on the fork.
- **Permissions:** `contents: read`, `pull-requests: write`, `issues: write`. No secrets.
- **Tag fetch:** `gh api repos/vshn/litellm/tags --paginate`, filter `^v[0-9]+\.[0-9]+\.[0-9]+$`, `sort -V | tail -n1`, default `v0.0.0`. The read-only `github.token` gives rate-limit headroom over unauthenticated 60/hr/IP.
- **Semver / label logic:** exactly one of `bump:patch|minor|major`; multiple bump labels or none produce a "disabled" comment that fails closed (no version computed).
- **Comment idempotency:** upsert by marker `<!-- auto-release-preview:v1 -->`, distinct from the upstream `🛠️ _Auto tagging ` marker so the two halves never overwrite each other.
- **Deliberately does NOT:** check out PR code, create tags, dispatch workflows, or touch upstream secrets.
- **Guardrail:** `if: github.event.pull_request.head.repo.full_name == github.repository` — same-repo PRs only, because forked PRs get a read-only token that cannot comment.

## 5. Upstream auto-tag (Workflows B + C)

- **Goal:** perform the privileged tag creation and dispatch on the upstream, where the token and the `prod` environment secret live.
- **Why upstream:** only the upstream token can push tags to `vshn/litellm` and dispatch `Publish Helm Chart` / `Build and preview deployment to prod`; only the upstream can resolve `environment: prod` and `secrets.KUBECONFIG_PROD`.
- **Why producer/consumer split:** the untrusted `pull_request` event is confined to B (read-only, no checkout). C runs on the trusted `workflow_run` event with write permissions and re-fetches PR state from the API.
- **Trust boundary:** the `pr-metadata` artifact is an untrusted hint that supplies only the PR number; C ignores its other fields and calls `pulls.get` for authoritative `state`, `merged`, `merge_commit_sha`, and labels. PR head code is never checked out.
- **Tag / dispatch / comment:** on a merged PR with exactly one bump label, create `refs/tags/<next>` at `merge_commit_sha` (idempotent via `getRef` guard + 422 handling), dispatch both workflow names on `refs/tags/<next>`, and upsert the released comment. Closed-unmerged and still-open PRs get their respective comments. The upstream marker `🛠️ _Auto tagging ` and wording are preserved for continuity with the existing action.
- **Secrets:** auto-tag itself needs only the upstream `GITHUB_TOKEN`; the dispatched workflows use upstream secrets (`GITHUB_TOKEN` for GHCR, `KUBECONFIG_PROD` via the `prod` environment). No secrets are added to the fork.

## 6. Concrete workflow skeletons (YAML)

Each block below is an **illustrative skeleton; pin SHAs before production use**. Action references already use pinned SHAs where known, but all versions must be re-verified before adoption. These are fenced examples in a document, not files under `.github/workflows/`, so they are not actionlinted here.

### A) Fork-side preview (fork repo, no secrets)

```yaml
name: Release preview (upstream tags)
on:
  pull_request:
    types: [opened, synchronize, reopened, labeled, unlabeled]

permissions:
  contents: read
  pull-requests: write # to post/update preview comment; issues: write also works
  issues: write

jobs:
  preview:
    # Same-repo PRs only. Forked PRs get read-only GITHUB_TOKEN and cannot comment.
    if: ${{ github.event.pull_request.head.repo.full_name == github.repository }}
    runs-on: ubuntu-latest
    steps:
      - name: Compute next version from upstream tags
        id: next
        env:
          GH_TOKEN: ${{ github.token }} # read-only is enough for public upstream tags
          UPSTREAM_REPO: vshn/litellm
          PR_NUMBER: ${{ github.event.pull_request.number }}
          LABELS_JSON: ${{ toJson(github.event.pull_request.labels.*.name) }}
        run: |
          set -euo pipefail
          latest="$(gh api "repos/${UPSTREAM_REPO}/tags" --paginate --jq '.[].name' \
            | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -n1)"
          latest="${latest:-v0.0.0}"
          bump=""
          echo "$LABELS_JSON" | grep -qx 'bump:major' && bump=major || true
          echo "$LABELS_JSON" | grep -qx 'bump:minor' && bump=minor || true
          echo "$LABELS_JSON" | grep -qx 'bump:patch' && bump=patch || true
          # fail closed on multiple bump labels
          count="$(echo "$LABELS_JSON" | grep -Ec '^bump:(major|minor|patch)$' || true)"
          if [ "$count" -gt 1 ]; then
            echo "next=" >> "$GITHUB_OUTPUT"
            echo "body=Found multiple bump labels; add exactly one of \`bump:patch|minor|major\`. <!-- auto-release-preview:v1 -->" >> "$GITHUB_OUTPUT"
            exit 0
          fi
          if [ -z "$bump" ]; then
            echo "next=" >> "$GITHUB_OUTPUT"
            echo "body=No bump label present (\`bump:patch|minor|major\`). Auto-tagging disabled. <!-- auto-release-preview:v1 -->" >> "$GITHUB_OUTPUT"
            exit 0
          fi
          IFS=. read -r major minor patch <<EOF
          ${latest#v}
          EOF
          case "$bump" in
            major) major=$((major+1)); minor=0; patch=0 ;;
            minor) minor=$((minor+1)); patch=0 ;;
            patch) patch=$((patch+1)) ;;
          esac
          next="v${major}.${minor}.${patch}"
          echo "next=$next" >> "$GITHUB_OUTPUT"
          {
            echo "body<<'EOF'"
            echo "🚀 Merging this PR will release \`${next}\` (based on upstream \`${UPSTREAM_REPO}\` tag \`${latest}\`)."
            echo
            echo "<!-- auto-release-preview:v1 -->"
            echo "EOF"
          } >> "$GITHUB_OUTPUT"

      - name: Upsert preview comment
        uses: actions/github-script@f28e40c7f34bde8b3046d885e986cb6290c5673b # v7.1.0
        env:
          BODY: ${{ steps.next.outputs.body }}
        with:
          script: |
            const marker = '<!-- auto-release-preview:v1 -->';
            const body = process.env.BODY;
            const {owner, repo} = context.repo;
            const issue_number = context.payload.pull_request.number;
            const comments = await github.paginate(github.rest.issues.listComments, {owner, repo, issue_number});
            const existing = comments.find(c => c.user?.type === 'Bot' && c.body?.includes(marker));
            if (existing) {
              await github.rest.issues.updateComment({owner, repo, comment_id: existing.id, body});
            } else {
              await github.rest.issues.createComment({owner, repo, issue_number, body});
            }
```

Notes: no checkout; no upstream secrets; reads upstream tags via public API; does NOT create tags or dispatch; marker differs from upstream action marker.

### B) Upstream unprivileged metadata producer

```yaml
name: PR metadata
on:
  pull_request:
    types: [opened, synchronize, reopened, labeled, unlabeled, closed]

permissions:
  contents: read

jobs:
  metadata:
    runs-on: ubuntu-latest
    steps:
      - name: Write PR metadata
        env:
          PR_NUMBER: ${{ github.event.pull_request.number }}
          PR_MERGED: ${{ github.event.pull_request.merged }}
          MERGE_COMMIT_SHA: ${{ github.event.pull_request.merge_commit_sha }}
          HEAD_SHA: ${{ github.event.pull_request.head.sha }}
          LABELS_JSON: ${{ toJson(github.event.pull_request.labels.*.name) }}
          BASE_REPO: ${{ github.repository }}
        run: |
          set -euo pipefail
          mkdir -p ./pr-metadata
          jq -n \
            --argjson number "$PR_NUMBER" \
            --argjson merged "${PR_MERGED:-false}" \
            --arg merge_commit_sha "${MERGE_COMMIT_SHA:-}" \
            --arg head_sha "${HEAD_SHA:-}" \
            --arg base_repo "$BASE_REPO" \
            --argjson labels "$LABELS_JSON" \
            '{number:$number, merged:$merged, merge_commit_sha:$merge_commit_sha, head_sha:$head_sha, base_repo:$base_repo, labels:$labels}' \
            > ./pr-metadata/pr.json
          cat ./pr-metadata/pr.json

      - name: Upload PR metadata
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: pr-metadata
          path: pr-metadata/pr.json
          retention-days: 1
```

Notes: no secrets, no write permissions, no checkout. Artifact is untrusted input for C.

### C) Upstream privileged auto-tag consumer

```yaml
name: Autorelease
on:
  workflow_run:
    workflows: ["PR metadata"]
    types: [completed]

permissions:
  contents: write
  issues: write
  pull-requests: write
  actions: write

jobs:
  create-release-tag:
    if: ${{ github.event.workflow_run.conclusion == 'success' }}
    runs-on: ubuntu-latest
    steps:
      - name: Download PR metadata artifact
        id: meta
        uses: actions/github-script@f28e40c7f34bde8b3046d885e986cb6290c5673b # v7.1.0
        with:
          script: |
            const runId = context.payload.workflow_run.id;
            const {owner, repo} = context.repo;
            const arts = await github.rest.actions.listWorkflowRunArtifacts({owner, repo, run_id: runId});
            const match = arts.data.artifacts.find(a => a.name === 'pr-metadata');
            if (!match) { core.setFailed('pr-metadata artifact not found'); return; }
            const dl = await github.rest.actions.downloadArtifact({owner, repo, artifact_id: match.id, archive_format: 'zip'});
            const fs = require('fs');
            fs.writeFileSync('pr-metadata.zip', Buffer.from(dl.data));
            core.setOutput('found', 'true');

      - name: Unpack metadata
        run: |
          set -euo pipefail
          unzip -p pr-metadata.zip pr.json > pr.json
          cat pr.json

      - name: Validate PR state and create tag / comment
        uses: actions/github-script@f28e40c7f34bde8b3046d885e986cb6290c5673b # v7.1.0
        env:
          TRIGGER_WORKFLOWS: |
            Publish Helm Chart
            Build and preview deployment to prod
        with:
          script: |
            const fs = require('fs');
            const meta = JSON.parse(fs.readFileSync('pr.json', 'utf8'));
            const {owner, repo} = context.repo;
            // TRUST BOUNDARY: re-fetch authoritative PR state from API; do not trust artifact alone.
            const pr = (await github.rest.pulls.get({owner, repo, pull_number: meta.number})).data;
            const labels = pr.labels.map(l => l.name);
            const bumpLabels = labels.filter(n => ['bump:patch','bump:minor','bump:major'].includes(n));
            const marker = '🛠️ _Auto tagging ';
            const comments = await github.paginate(github.rest.issues.listComments, {owner, repo, issue_number: pr.number});
            const existing = comments.find(c => c.user?.login === 'github-actions[bot]' && c.body?.includes(marker));
            async function upsert(body) {
              if (existing) await github.rest.issues.updateComment({owner, repo, comment_id: existing.id, body});
              else await github.rest.issues.createComment({owner, repo, issue_number: pr.number, body});
            }
            if (bumpLabels.length !== 1) {
              if (bumpLabels.length > 1) await upsert(`Found ${bumpLabels.length} bump labels (${bumpLabels.map(l=>'`'+l+'`').join(', ')}), please make sure you only add one bump label.\n\n${marker}disabled_`);
              return;
            }
            const bump = bumpLabels[0].split(':')[1];
            const tags = await github.paginate(github.rest.repos.listTags, {owner, repo, per_page: 100});
            const semvers = tags.map(t=>t.name).filter(n=>/^v\d+\.\d+\.\d+$/.test(n));
            semvers.sort((a,b)=>{const pa=a.slice(1).split('.').map(Number), pb=b.slice(1).split('.').map(Number); for(let i=0;i<3;i++){if(pa[i]!==pb[i]) return pb[i]-pa[i];} return 0;});
            const latest = semvers[0] || 'v0.0.0';
            let [maj,min,pat] = latest.slice(1).split('.').map(Number);
            if (bump==='major'){maj++;min=0;pat=0;} else if (bump==='minor'){min++;pat=0;} else {pat++;}
            const next = `v${maj}.${min}.${pat}`;
            const releaseURL = `${process.env.GITHUB_SERVER_URL}/${owner}/${repo}/releases/tag/${next}`;
            if (pr.state === 'closed' && pr.merged === true) {
              if (!pr.merge_commit_sha) { core.setFailed('merged PR has no merge_commit_sha'); return; }
              // idempotency: skip if tag already exists; also handle 422 race
              try {
                await github.rest.git.getRef({owner, repo, ref: `tags/${next}`});
                core.info(`Tag ${next} already exists, skipping creation`);
              } catch (e) {
                if (e.status !== 404) throw e;
                try {
                  await github.rest.git.createRef({owner, repo, ref: `refs/tags/${next}`, sha: pr.merge_commit_sha});
                  core.info(`Created tag ${next} at ${pr.merge_commit_sha}`);
                } catch (createErr) {
                  if (createErr.status !== 422) throw createErr;
                  core.info(`Tag ${next} created concurrently, treating as success`);
                }
              }
              const names = process.env.TRIGGER_WORKFLOWS.split('\n').map(s=>s.trim()).filter(Boolean);
              const {data: wfData} = await github.rest.actions.listRepoWorkflows({owner, repo, per_page: 100});
              for (const name of names) {
                const matches = wfData.workflows.filter(w=>w.name===name);
                if (matches.length===0) { core.warning(`No workflow named ${name}`); continue; }
                for (const wf of matches) {
                  await github.rest.actions.createWorkflowDispatch({owner, repo, workflow_id: wf.id, ref: `refs/tags/${next}`});
                  core.info(`Dispatched ${name} (${wf.id}) for ${next}`);
                }
              }
              await upsert(`🚀 This PR has been released as [\`${next}\`](${releaseURL})\n\nTriggering workflows ${names.map(n=>'`'+n+'`').join(', ')}\n\n${marker}enabled_ with label \`bump:${bump}\``);
            } else if (pr.state === 'closed') {
              await upsert(`This PR has been closed unmerged. No new release will be created for these changes\n\n${marker}disabled_`);
            } else {
              const names = process.env.TRIGGER_WORKFLOWS.split('\n').map(s=>s.trim()).filter(Boolean);
              await upsert(`🚀 Merging this PR will release \`${next}\`\n\nMerging will trigger workflows ${names.map(n=>'`'+n+'`').join(', ')}\n\n${marker}enabled_ with label \`bump:${bump}\``);
            }
```

Notes: runs only on successful `PR metadata` run; NEVER checks out PR code; artifact is untrusted hint; re-fetches PR via API; idempotent tag creation with 422 handling; dispatches the two workflow names on `refs/tags/<next>`; preserves upstream marker/wording; uses upstream `GITHUB_TOKEN` but runs upstream so dispatched workflows use upstream secrets/environment (`KUBECONFIG_PROD`). Pin action SHAs before production.

## 7. Fork ↔ upstream interaction

Numbered sequence:

1. A PR is opened/updated in the fork with a bump label (`bump:patch|minor|major`).
2. Workflow A reads upstream tags via the public API, computes the next version, and upserts the preview comment on the **fork** PR. It creates no tag and dispatches nothing.
3. The change is propagated upstream by the normal fork sync/PR process (out of scope for this proposal).
4. The upstream PR triggers Workflow B (unprivileged), which uploads the `pr-metadata` artifact.
5. Workflow C (`workflow_run` of B) runs privileged on the upstream, re-fetches the PR from the API, and validates merged state plus exactly one bump label.
6. If merged with one bump label, C creates the tag idempotently at `merge_commit_sha`, dispatches `Publish Helm Chart` and `Build and preview deployment to prod` on `refs/tags/<next>`, and upserts the released comment on the **upstream** PR.
7. If closed unmerged, C upserts the unmerged comment; if still open, it upserts the preview comment.

For fork-to-upstream PRs, step 2 moves upstream per alternatives A1–A3 in [§3](#3-design-decision-fork-model--trigger-choice).

```mermaid
sequenceDiagram
    participant Dev as Developer
    participant Fork as Fork PR
    participant Up as Upstream vshn/litellm
    participant GA as GitHub Actions

    Dev->>Fork: Open/update PR with bump label
    Fork->>GA: Workflow A (pull_request)
    GA->>Up: GET /repos/vshn/litellm/tags
    Up-->>GA: public tags
    GA->>Fork: upsert preview comment (marker auto-release-preview:v1)
    Note over Fork,Up: Change propagated upstream by normal fork sync (out of scope)
    Up->>GA: Workflow B (pull_request, unprivileged)
    GA->>GA: upload pr-metadata artifact
    GA->>GA: Workflow C (workflow_run of B, privileged)
    GA->>Up: re-fetch PR via API (authoritative)
    alt merged + exactly one bump label
        GA->>Up: create tag refs/tags/next at merge_commit_sha
        GA->>Up: workflow_dispatch Publish Helm Chart @ refs/tags/next
        GA->>Up: workflow_dispatch Build and preview deployment to prod @ refs/tags/next
        GA->>Up: upsert released comment (marker Auto tagging)
    else closed unmerged
        GA->>Up: upsert unmerged comment
    else still open
        GA->>Up: upsert preview comment
    end
```

## 8. Limits / assumptions / risks

- **Baseline assumption:** PRs are opened inside the fork (same-repo). Fork-to-upstream preview needs A1/A2/A3 from [§3](#3-design-decision-fork-model--trigger-choice).
- **Public tags:** upstream tags are public; unauthenticated reads are rate-limited (60/hr/IP). The read-only `github.token` gives headroom. No upstream secret is needed for the fork half.
- **Action cannot be reused unchanged:** `pr-label-tag-action` reads `github.context.repo` tags (would read the fork's tags) and requires a `pull_request` payload (cannot run under `workflow_run`/`issue_comment`). The proposal reimplements minimal semver/comment/dispatch logic aligned with v1.3.1.
- **Trust boundary:** C trusts only API-re-fetched PR state; the artifact supplies only the PR number. PR head code is never checked out — this is the key guardrail.
- **`workflow_run` rollout:** C only fires after the producer file exists on the upstream default branch; rollout order matters (see below).
- **Tag race:** two merged PRs could compute the same next version. The `getRef` guard plus 422 "reference already exists" handling make creation idempotent; a concurrent creator is treated as success.
- **Comment identity:** upstream keeps the `🛠️ _Auto tagging ` marker; the fork uses the distinct `<!-- auto-release-preview:v1 -->` marker so the two halves never overwrite each other.
- **Minimal permissions:** A needs `pull-requests`/`issues: write` for the comment; B is read-only; C needs `contents`/`issues`/`pull-requests`/`actions: write`.
- **`pull_request_target`:** documented as an alternative but blocked by default on public repos and unsafe with PR-head checkout — do not default to it.
- **Secrets:** no secrets are added to the fork; upstream secrets stay upstream (`KUBECONFIG_PROD` via the `prod` environment). Auto-tag itself needs only `GITHUB_TOKEN`.
- **Semver only:** `vX.Y.Z`; no prerelease or build metadata.
- **Document only:** no production workflow YAML is added to this repository; fenced YAML is not actionlinted.
- **Rollout order:** merge B then C upstream, add A in the fork, then verify with a labeled test PR.

## 9. Open questions for maintainer decision

- Confirm the fork model: are PRs opened inside the fork (baseline), or is fork-to-upstream the target (needs A1/A2/A3)?
- Accept three YAML files realizing two logical workflows (A fork preview + B producer + C consumer)? The requester said "2 workflows"; B + C are the two upstream workflows, A is the fork-side preview.
- Should the upstream-side preview in C remain for open upstream PRs, or be dropped in favour of A only?
- Is keeping the upstream marker `🛠️ _Auto tagging ` (and a distinct fork marker) acceptable for continuity?
- Is the tag-race hardening (`getRef` guard + 422 handling) sufficient, or is a serialization lock preferred?
- Who owns the upstream rollout in `vshn/litellm` (merge B then C, then verify with a labeled test PR)?
- The pre-existing `.opencode/package.json` modification in this working tree is unrelated and is intentionally not committed.

## 10. References

- Issue: [bacluc-agent/agent-vshn-todo#125](https://github.com/bacluc-agent/agent-vshn-todo/issues/125)
- Agent run: [bacluc-agent/agent-vshn-runner actions run 50337140699](https://github.com/bacluc-agent/agent-vshn-runner/actions/runs/50337140699)
- Upstream workflow: [`vshn/litellm/.github/workflows/auto-release.yaml`](https://github.com/vshn/litellm/blob/main/.github/workflows/auto-release.yaml)
- Action source (pinned): [`projectsyn/pr-label-tag-action@796e1eaeafa4de313848e03bd5341d55a08a596d`](https://github.com/projectsyn/pr-label-tag-action/tree/796e1eaeafa4de313848e03bd5341d55a08a596d)
- Dispatched workflows: [`helm-release.yml` (Publish Helm Chart)](https://github.com/vshn/litellm/blob/main/.github/workflows/helm-release.yml), [`prod.yml` (Build and preview deployment to prod)](https://github.com/vshn/litellm/blob/main/.github/workflows/prod.yml)
- GitHub docs: [events that trigger workflows](https://docs.github.com/en/actions/writing-workflows/choosing-when-your-workflow-runs/events-that-trigger-workflows), [`pull_request_target`](https://docs.github.com/en/actions/writing-workflows/choosing-when-your-workflow-runs/events-that-trigger-workflows#pull_request_target), [`workflow_run`](https://docs.github.com/en/actions/writing-workflows/choosing-when-your-workflow-runs/events-that-trigger-workflows#workflow_run), [permissions and `GITHUB_TOKEN`](https://docs.github.com/en/actions/security-for-github-actions/security-guides/automatic-token-authentication), [workflow dispatch API](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event), [git refs API](https://docs.github.com/en/rest/git/refs)
