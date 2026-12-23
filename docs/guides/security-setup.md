# A security setup for agent sessions

How to set up the credentials and gates behind a fleet of agent sessions, so that what a session can do is something you
chose. Read [Choosing a pattern](choosing-a-pattern.md) first for what the labels mean: **[plugin]**, **[your tools]**,
**[practice]**. This guide is the one place the plugin's security advice is collected. The plugin enforces none of it
except where a line is labelled **[plugin]**.

## Where the boundary sits

The plugin runs many sessions that push branches and open pull requests as you. Each session can do what its credential
and its operating-system user can do, whatever its instructions say. A session that reads a hostile issue or file can be
talked into an action you never asked for. Two limits apply, and you choose both whether you mean to or not. The
credential limits what GitHub lets a session do: § The agent token narrows it to the repositories the sessions work on,
§ Git over HTTPS through the `gh` credential helper uses it without leaving a copy in a repository, and § The release
gate stands in front of what reaches the people who install your code. For a session that runs without per-call prompts
(bypass), the isolation of the host
is the other limit: the token does not limit the files, other credentials or network the operating-system user can reach
(§ Permission modes). § What this does not protect against says what stays open.

## First, find what else can reach GitHub

A scoped token narrows nothing while a wider credential is still reachable. Before you create it, list what a session
can already use, and remove or narrow each:

- the machine's current `gh` login (`gh auth status`), commonly an OAuth token with full repository rights; log it out.
  By default `gh auth logout` "revokes the selected account's GitHub CLI OAuth token and removes its saved
  authentication locally", but "Independently issued tokens are not revoked", and "Other token types and unrecognized
  token formats are removed locally, with a warning that they were not revoked" (https://cli.github.com/manual/gh_auth_logout).
  A pasted or independently issued token is therefore not revoked by `gh auth logout`: revoke it on GitHub's token
  settings page;
- another git credential helper or the operating system's keychain (`git config --get-all credential.helper`);
- `GH_TOKEN` or `GITHUB_TOKEN` exported in a profile, and classic tokens in dotfiles or `.env` files;
- an SSH key that reaches every repository you own. A key on disk without a passphrase is usable by any session whether
  or not an agent has loaded it, so unloading it changes nothing; delete it on GitHub if sessions push over HTTPS;
- GitHub access granted to connectors, MCP servers or the app your sessions run in: read your account's authorized
  applications and tokens pages.

## The agent token

**[practice]** Give the sessions a **fine-grained personal access token** and nothing wider: one per machine, scoped to
the repositories the sessions work on.

- **One resource owner.** "Each token is limited to access resources owned by a single user or organization." A
  repository of another owner needs its own token.
- **Public repositories stay readable.** "Tokens always include read-only access to all public repositories on GitHub"
  (same page), so selecting repositories limits what the token can write and what it can read of private ones.
- **Selected repositories only.** Choose "Only select repositories" and name them. A repository you create later is
  outside the token until you add it.
- **An expiry.** GitHub says "Infinite lifetimes are allowed but may be blocked by a maximum lifetime policy set by your organization or enterprise owner" (https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens), so a token can have no expiry. Choose a date and put the
  renewal on a calendar: an expired token fails every session's push at once, which you will see, where a token that
  never expires is a standing risk nobody looks at.
- **One per machine,** so a lost or suspect machine costs one revocation.

Repository permissions to grant, with what each buys and costs. **Leave every permission not listed at "No access"**,
Secrets, Variables, Environments and Webhooks above all: a session holding one of those can read or change what the
release gate depends on.

| Permission | Level | What it buys | What it costs |
| --- | --- | --- | --- |
| Metadata | read | Required by every token | Nothing |
| Contents | read and write | `git push` and merging a pull request (the permission GitHub's REST merge endpoint needs; the `gh pr merge` GraphQL path was not probed) | A session can push any branch the rulesets allow and merge its own change, so the "never merge your own pull request" rule is not enforced (§ What this does not protect against) |
| Pull requests | read and write | Opening, editing and reviewing pull requests | Comments and reviews under your name |
| Issues | read and write | Filing and commenting on issues | Comments under your name |
| Actions | read | Reading workflow runs, jobs and logs | A session cannot re-run or cancel a run (those are Actions write); you re-run from the browser. Write is an option (below) |
| Commit statuses | read | Reading a commit's statuses, which the watcher's fallback below reads | Nothing |
| Workflows | none, or write only if sessions edit workflows | GitHub documents it for the API's file and ref endpoints that change `.github/workflows/` | Leaving it off keeps a session from pushing a workflow change that the release job would later run with the App's key; a plain push of a workflow change without it was not probed |
| Administration | none | | A session cannot change repository settings, rulesets or collaborators |
| Deployments | none | | A session cannot approve a pending deployment (§ The release gate) |

**If you give it Actions write.** Read is the narrower choice and the one this guide recommends. Write buys re-running
failed jobs, cancelling a run and starting a `workflow_dispatch` run from a session, so a flaky job needs no trip to
the browser. It also lets a session approve a fork pull request's run that your repository's approval setting holds
for an outside contributor, re-run or cancel any run, enable or disable a workflow, delete runs, run logs, artifacts
and caches, and change the repository's OIDC subject-claim template, which matters where a cloud provider trusts its
workflow tokens (all Actions write, per GitHub's permission reference). A dispatched run starts any
`workflow_dispatch` workflow on a ref and with inputs the session chooses, with that workflow's permissions and
secrets, so a manually started publish or deploy workflow needs an environment with a required reviewer and a
deployment-branch rule. § The release gate says what a re-run of a release run does.

Fine-grained tokens have documented limits beyond one owner: they cannot call the Checks API, and they cannot
contribute to public repositories you are not a member of, or to repositories where you are an outside collaborator.
For those, no fine-grained token works.

**Check runs on a private repository.** GitHub's permission list has no "Checks" permission. On a **private** repository
a fine-grained token is refused the check-run reads and the pull request's `statusCheckRollup` contexts. Workflow runs,
jobs and commit statuses stay readable through the Actions and Commit statuses permissions, and `orch-pr-watch` falls
back to them when it detects the refusal (`docs/platform-notes.md` § GitHub reads (probed), "Checks refused to a
token"). Any credential with full repository access reads check runs (the default `gh` login, a classic token with the
`repo` scope), and each is the wide credential this guide replaces; a GitHub App installation token with Checks read is
the narrow way, and was not probed here.

## Git over HTTPS through the `gh` credential helper

**[practice]** Point your checkouts at `https://` remotes and let `gh` supply the token, so the token is not in a
remote URL or a file of a repository.

- `gh auth setup-git`: it "configures `git` to use GitHub CLI as a credential helper", and `git push` over HTTPS
  then asks `gh` for the token.
- **Order.** Log out the wide login first (§ First, find what else can reach GitHub), then log in with the fine-grained
  token (or export it as `GH_TOKEN`), then run `gh auth setup-git`. The agent token is the one login or variable to
  keep.
- **Storing the token is a trade.** `gh auth login --with-token` reads the token from standard input, and the `gh`
  manual says it is meant for a classic token and advises `GH_TOKEN` for a fine-grained one. A stored login lives in the
  system credential store, where any session can print it (`gh auth token`); without a credential store `gh` falls back
  to a plain-text file in its config folder. `GH_TOKEN` sits in the environment of every process that inherits it. Pick
  one knowing that, and read the token from a prompt, not an `echo` that lands in your shell history.
- **No token in a remote URL** (`https://<token>@github.com/...`): the remote is plain text in the checkout's
  `.git/config`, every worktree of that checkout shares it, and `git remote -v` prints it.
- **A noreply commit address.** A commit carries its author email in the history for good, and a public repository
  makes it world-readable. Set `git config user.email` to your GitHub noreply address
  (`<id>+<username>@users.noreply.github.com`), and see `CONTRIBUTING.md` § Use a GitHub noreply address for your
  commits for the account settings. A fresh clone that reads a different global address commits with that one.

## The release gate

**[practice]** If installs of your code follow a branch, make a merge to your default branch not enough to reach them.
Four parts do it, and each is a setting you make on your own repository:

- **Installs follow a protected branch.** Point the install line at a branch only your release job moves, in the same
  push as the default branch and the release tag. A ruleset on that branch and one on `v*` tags that name your release
  GitHub App as the only actor that may bypass them mean no session's token can move either; without them, any token
  with Contents write can.
- **The release job waits for you.** If you gate releases with a deployment environment, give it a required reviewer.
  Three settings make that hold: a deployment-branch rule that allows the default branch only (without it, a session
  pushes a branch whose workflow names the environment and you approve branch code), no administrator bypass, and the
  App's key stored on the environment, not as a repository secret, so that it reaches only a run you approved. Another
  mechanism that holds the release key until a person approves works too; the point is that no session can supply
  the approval.
- **A session cannot approve a deployment.** Approving a pending deployment is a Deployments-write action, which the
  token above does not hold. With Actions write, a session can also re-run an approved release run; whether that
  re-run's release job asks for approval again is not verified (GitHub's documentation does not say, and a run's
  history does not show whether a second approval was asked). If you give it write, treat a re-run as possibly
  reaching the release key without a new approval. The next bullet's refusal when the default branch has moved is
  needed either way: it is what keeps an old approved run from releasing an old commit again. If the account that
  triggers a release is also the one that approves it, GitHub's "prevent self-review" must be off for that approval to
  work; turn it on only when a second account approves.
- **A run releases only the commit it tested.** Make the job release nothing when the default branch has moved since,
  and ask for approval only when the merge releases something; however your project decides whether a merge releases
  (a commit or title convention, a label), check who can set it.

**Read before you approve.** You approve the range since the last release, not the last merge, and a rejection only
waits: the change stays on the default branch and the next release asks again with it inside. The approved run executes
that commit's workflow and release script with the App's key, so read the compare page, the workflow files and any
script the release job runs above all. You can have a session pre-read that range; it is itself a session, so it narrows what
you read, not whether you read.

**Pinning.** An install pinned to a full commit SHA cannot move. A tag can be moved only by whoever may edit its
ruleset, if you
protect tags with one (`README.md` § Pinning to a release).

## Permission modes

**[your tools]** Claude Code's permission mode decides which calls a session asks about. The plugin sets none: setup
never sets a permission mode (`README.md` § Setup), and a seat runs in the mode you started it in. The trade-offs, mode
by mode:

- **Bypass (`--dangerously-skip-permissions`, or `--permission-mode bypassPermissions`) is the smoothest way to run
  seats unattended.** A prompt stalls a seat nobody is watching, and bypass has none. The workspace app the plugin's
  Paradev preset supports launches its bundled Claude agent this way by default (its docs: "The bundled Claude, Codex,
  and Antigravity configurations default to their most permissive bypass flags (for example `claude
  --dangerously-skip-permissions`)", https://docs.paradev.com/terminal-presets, read 2026-12-15).
- **What bypass gives up.** Anthropic documents it for isolated environments only: "Only use this mode in isolated
  environments like containers, VMs, or dev containers without internet access, where Claude Code cannot damage your
  host system", and "Most tool calls run unreviewed in `bypassPermissions` mode, so prompt injection or unintended
  actions can go unchecked. For background safety checks with far fewer permission prompts, use auto mode instead" (https://code.claude.com/docs/en/permission-modes, read 2026-12-15). A bypassed session can
  do anything its token and its operating-system user can do, with no per-call check. Deny rules still block, and an
  explicit ask rule still prompts; allow rules have no effect.
- **A preset seat is not isolated by default.** The preset launches the agent in a worktree on your host, and the
  workspace app's own docs say "Worktrees separate files, but do not sandbox processes" (https://docs.paradev.com/agents/claude-code).
  Isolating those seats means running the host that launches them inside a VM or container; a worktree does not do it.
- **The credential is then the only repository-side limit.** The fine-grained token (§ The agent token) limits what a
  bypassed session can
  do to your repositories, and nothing else. It does not limit the files, other credentials or network the
  operating-system
  user can reach; a container or VM does. A host that is not isolated exposes everything the user can read.
- **To narrow bypass:** run it inside a container, a VM or Anthropic's reference dev container, as a non-root user,
  with a token scoped as above and no host secrets mounted. Anthropic: "Always run `--dangerously-skip-permissions`
  sessions inside a container, a VM, or the sandbox runtime" (https://code.claude.com/docs/en/sandbox-environments), and
  "Avoid mounting host secrets such as `~/.ssh` or cloud credential files into the container; prefer repository-scoped
  or
  short-lived tokens" (https://code.claude.com/docs/en/devcontainer). A container is not enough on its own: "dev containers do not prevent a malicious
  project from exfiltrating anything accessible inside the container, including the Claude Code credentials" under
  `--dangerously-skip-permissions`, so "Only use dev containers when developing with trusted repositories", and keep the
  network limited ("without internet access", or the reference container's `init-firewall.sh`, which "limits outbound
  traffic to the destinations the script allows"). Anything the container can hold, such as the scoped token, is
  reachable by a hostile project. Inside it, "Claude can still modify any file in the bind-mounted workspace, which
  appears directly on your host" (same page).
- **Auto mode (`--permission-mode auto`) plus `/orc-settings` is the alternative.** Auto mode has "a separate classifier
  model" review each action, and "reduces permission prompts but does not guarantee safety". `/orc-settings` adds allow
  rules for the plugin's own everyday commands. Expect getting fully quiet to be troublesome, for three reasons:
  - The classifier blocks by default "launching an autonomous agent loop that runs without human approval or a sandbox,
    such as one started with `--dangerously-skip-permissions`", which is how a seat is launched.
  - "If the classifier blocks an action 3 times in a row or 20 times total, auto mode pauses and Claude Code resumes
    prompting." A seat nobody watches then waits. It also blocks a force push by default.
  - Several shell forms ask under every rule set short of a blanket `Bash` rule or auto mode (a `$?`, `$(...)` or
    `${...}`, `bash -c`, `bash <file>`; `docs/platform-notes.md` § Shell forms that ask), and a project's own commands
    and a script run still ask (`README.md` § Setup).
- **Run every session in one permission-mode class.** A message sent to a session in a different class is held for a
  human (`docs/reference.md` § Troubleshooting).

## What this does not protect against

- **The same operating-system user.** Everything in your home folder stays readable to a session: browser data, other
  tokens, `.env` files. Any session can print the token it uses. The setup shrinks one credential's reach; it does not
  isolate the user.
- **A session driving your signed-in browser.** Tools that control the desktop or the browser act as you on a site
  where you are signed in, including approving a deployment or editing a ruleset, if you use those; the token's missing
  permissions do not matter on that path. Keep any account that can approve signed in only where sessions' tools do not
  reach.
- **A merge is gated only by your ruleset.** With Contents write a session can merge any pull request its account may
  merge: if the ruleset asks for no approvals, or the session merges as the account that would approve, nothing stops
  it. Required checks come from the pull request's own workflow files, so a pull request that can change those files
  can weaken them. If you set up § The release gate, nothing reaches an install that follows your release branch or a
  tag until you approve a release, and your read of that release is the check. An install that follows the default
  branch is not gated by it.
- **A rule that sessions must not merge their own pull requests, if you have one, is a convention.** The token allows
  merging, and only the instructions sessions read hold it.
- **What Contents write also allows:** deleting a branch no ruleset protects, pushing a tag no ruleset guards, and
  editing or deleting GitHub Releases.
- **Private-repository checks.** A fine-grained token cannot read check runs there (§ The agent token).
- **A token that leaks.** Expiry and revocation limit how long it works; they do not undo what it did.
- **Pasted or fetched text.** An issue, a web page or a file can carry instructions. A session is a model reading
  text, so when it is fooled the credential's reach is what holds.
