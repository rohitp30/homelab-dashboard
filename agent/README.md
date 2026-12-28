# GitHub agent loop

The loop polls GitHub notifications for mentions and review requests in repositories you
choose. An agent reads a fresh checkout and the thread, then saves a draft after a
separate review. The wrapper can publish drafts as comments, code reviews, or pull
requests. The dashboard can use the same helpers to read drafts and see running tasks.

## Trust model

- New installations watch zero repositories. Draft mode requires a separate
  `post` command to publish a result.
- The read role uses a deny-by-default OpenCode profile with no shell, file writes
  or external-directory access. Repository OpenCode configuration is disabled.
  The independent reviewer also uses a read-only OpenCode profile. The loop
  refuses any harness besides OpenCode for the read role.
- The write role is available only when both the repository matches `write_repos`
  and the requester is trusted for that repository. For review requests, the loop
  checks who requested the review from your GitHub account. A write agent can run code in
  its checkout under your OS account. Only enable write access for people and
  repositories you trust with that access. Other write harnesses use their normal
  approval mode. The swarm role serves the owner's dashboard chat.
- The wrapper has the permissions of your authenticated GitHub CLI account. Limit
  that account's repository access to the applications you want it to manage.
  Use a dedicated OS account if the loop shares a machine with sensitive files
  or services. The OpenCode rules control its tools within that account.

## Install

On Linux, install Python 3.11 or later, Git, the [GitHub CLI](https://cli.github.com/),
and [OpenCode v2](https://opencode.ai/docs/). Sign in with `gh auth login` and
configure an OpenCode provider and model. The user timer requires systemd.
Install Orchestrator if you want its dashboard sessions or per-role account and
reasoning effort overrides.

From the repository root:

```sh
install -d "$HOME/.config/opencode/agent" "$HOME/.config/opencode/skills/needs-owner"
install -m 644 deploy/opencode-agent/*.md "$HOME/.config/opencode/agent/"
install -m 644 deploy/opencode-skills/needs-owner/SKILL.md "$HOME/.config/opencode/skills/needs-owner/"
install -Dm755 deploy/bin/needs-owner "$HOME/.local/bin/needs-owner"
```

The profiles use OpenCode's home expansion for file and external-directory rules.
Shell rules match command text. Use `opencode debug agents --standalone` to inspect
the resolved profiles after installing them. [OpenCode permission documentation](https://opencode.ai/docs/permissions/)

The default data directory is `~/gh-agent`. Set `GH_AGENT_HOME` to an absolute
path to use another location. Existing configuration, state, drafts, checkouts,
tasks, logs, and session labels can stay where they are. Point the loop and the
dashboard at the same directory.

```sh
export GH_AGENT_HOME="$HOME/gh-agent"
install -d -m 700 "$GH_AGENT_HOME"
if [ ! -e "$GH_AGENT_HOME/config.json" ]; then
  install -m 600 agent/config.example.json "$GH_AGENT_HOME/config.json"
fi
```

## Configure

Edit `config.json` or use the dashboard's agent settings when available. Start with
an exact repository name such as `octocat/hello-world` in `repos` and leave the mode
on `draft`. Repository lists support wildcards. `ignore_repos` excludes a watched match.

- `github_login` defaults to the dashboard's GitHub login setting and then to
  the authenticated login from `gh api user`. `owner_name` defaults to the
  dashboard's Owner name and then to that login. Set `trusted_users` to an explicit list
  of GitHub logins or leave it at `null` to trust only the owner. An empty list
  trusts nobody. `repo_trusted_users` can override it for an exact repository.
  Use `"@collaborators"` only when all collaborators should be trusted.
- `header` accepts `{owner}` and `{model}`. If you change the header or migrate
  from a custom header, put the distinctive marker text from older posts in
  `agent_marks` so the loop can recognize its own previous replies.
- `model` is the shared model. An empty value lets the harness use its own
  model default. `agents.read`, `agents.write`, and `agents.swarm` can each
  override `harness`, `model`, `account`, and `effort`. Omitted overrides
  inherit `opencode-v2` and the shared model. An account is an Orchestrator account ID.
  Choose a model and effort supported by the selected harness. Use
  `ao agent ls --json` to see harnesses and `ao spawn --help` for account
  and effort options.
- `runner: "orchestrator"` runs tasks in dashboard-visible Orchestrator sessions.
  The default runner launches OpenCode directly. A different harness or a
  configured account or effort requires an Orchestrator harness that supports chat. `GH_AGENT_RUNNER`
  overrides the config runner. The OpenCode executable can be overridden with
  `GH_AGENT_OPENCODE` in the process environment.
- `post_repos` opts matching repositories into auto-posting. `mode: "post"`
  opts all watched repositories into auto-posting. Review the draft results and
  trust settings before enabling either option.

Use the CLI from the checkout:

```sh
python3 agent/gh_agent.py status
python3 agent/gh_agent.py baseline
python3 agent/gh_agent.py run octocat/hello-world 42
python3 agent/gh_agent.py list
```

`baseline` marks current notifications as seen so later polls start with new
activity. `run` saves a draft. After reviewing the draft, use
`python3 agent/gh_agent.py post /path/to/draft.md` to publish it.

To install and enable the user timer, create a stable link to this checkout:

```sh
install -d "$HOME/.local/share" "$HOME/.config/systemd/user"
ln -s "$PWD" "$HOME/.local/share/homelab-dashboard"
install -m 644 deploy/gh-agent/gh-agent.{service,timer} "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now gh-agent.timer
```

If the link already points to this checkout, reuse it. If you use a custom data
directory, set `Environment="GH_AGENT_HOME=/path/to/agent-data"` under `[Service]`
in a `systemctl --user edit gh-agent.service` drop-in before enabling the timer.
Set any other required service environment overrides in the same drop-in.
The poller gives each task unit the same data directory.

## Uninstall

Disable the timer with `systemctl --user disable --now gh-agent.timer`. Let
running `gh-agent-task-*` units finish, then remove the two unit files and any
drop-in you installed. Run `systemctl --user daemon-reload`, then remove the
checkout link and the profiles, skill, and helper installed above. The data directory
can be kept for later reinstalls or backed up before removal.
