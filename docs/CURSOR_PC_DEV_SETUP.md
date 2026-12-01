# Cursor on your PC — Everde development (laptop optional)

**Goal:** Work on Everde Operations from your **desktop/workstation PC** with the **agent laptop off**.  
You only need the laptop for **scheduled PowerShell jobs** (Freight Monday email, XXTT daily, DataDrops sync). Those can stay on the laptop; you do **not** need them on the PC.

This mode is for: **code edits, email copy/template changes, git, Vercel, Neon, Teams bot / KAOWT / portal / Freight pipeline scripts** — then push so cloud + the laptop’s next scheduled run pick them up.

---

## 0. Paste this into Cursor on the PC (first chat)

```
You are setting up and then helping with Everde AI Operations development on my WORKSTATION PC.

Read and follow:
  docs/CURSOR_PC_DEV_SETUP.md
(in the everde-ai-operations repo; if the repo is not open yet, clone it first per that doc).

Also read AGENTS.md and .cursor/rules/ before large changes.

Scope for THIS machine:
- YES: git pull/commit/push, Vercel portal deploys, Neon/KAOWT DB work, Teams bot code + Azure deploy scripts, Freight/email TEMPLATE and script edits, portal/WCRO/KAOWT UI.
- NO: do not register or rely on Everde-* Windows scheduled tasks here; do not require Outlook/Excel COM or laptop-only UNC paths for day-to-day coding.
- Do NOT treat a Desktop zip/copy as source of truth — use a git clone of origin.

Repo: https://github.com/ivaneverde/EverdeOperations.git
Default branch: master
Canonical folder name on disk: everde-ai-operations

After setup, tell me the folder path you opened and confirm git remote + branch. Then wait for my next task.
```

**Day-to-day** (repo already cloned), paste:

```
Open everde-ai-operations (git clone of ivaneverde/EverdeOperations, branch master).
Read AGENTS.md. This is PC development mode: code + git + Vercel + Neon + bot/KAOWT/Freight script edits. No scheduled tasks on this PC.
Continue with: <describe the task>
```

---

## 1. One-time setup on the PC (agent should do / verify)

### 1.1 Clone (not Remote SSH, not a zip)

```powershell
cd $env:USERPROFILE
# Or Documents / a Dev folder you prefer:
# cd $env:USERPROFILE\Documents
git clone https://github.com/ivaneverde/EverdeOperations.git everde-ai-operations
cd everde-ai-operations
git checkout master
git pull
```

Open that folder in Cursor (**File → Open Folder**), or open multi-root later if you also clone Preliminary Order.

Optional second repo (only if needed):

```powershell
git clone <sales-ai-agent-remote-if-you-have-one> "$env:USERPROFILE\Documents\sales-ai-agent"
```

Workspace file on the laptop points at fixed paths; on the PC, open the clone folder directly unless you recreate `Everde.code-workspace` with local paths.

### 1.2 Confirm remote

```powershell
git remote -v
# expect: origin  https://github.com/ivaneverde/EverdeOperations.git
git status -sb
```

### 1.3 Secrets (copy once from laptop or password manager — never commit)

| App | Typical file | Used for |
|-----|--------------|----------|
| Portal | `.env.local` | Vercel-related local, Blob, auth, etc. |
| Teams bot | `teams-claude-bot/.env` (or project docs’ names) | Azure Bot / Claude / OpenAI |
| KAOWT | env as documented for that app / Vercel project | Neon + saving |

If files are missing, agent should list which keys are required from `AGENTS.md` / `.env.example` files and **ask Ivan** — do not invent secrets.

### 1.4 Node / tools

- Node LTS + npm  
- Git  
- For Python freight scripts when editing/running locally: Python 3.x + whatever `scripts/freight` needs  
- Vercel CLI / `gh` only if you use them from the PC  

`npm install` at repo root (and bot package if working there).

### 1.5 Network

- **GitHub / Vercel / Neon / Azure:** normal internet.  
- **Share `\\192.168.190.10\...`:** only if the task needs live Excel drops; then VPN. Most template/email-copy/git tasks do **not** need the share.

---

## 2. What this PC is for vs not for

| Do here | Leave on agent laptop |
|---------|------------------------|
| Edit portal, bot, KAOWT, Freight **scripts** | `Everde-*` Task Scheduler jobs |
| Change dashboard **email text** / compose logic | Actually **sending** Monday Freight email via Outlook |
| `git commit` / `git push` → Vercel | DataDrops sync / XXTT Gmail fetch schedule |
| Neon migrations / KAOWT app deploys | Excel COM load-board on that box |
| PR / review / docs | Laptop must be on for unattended weekly runs |

After you push, the laptop’s next scheduled run uses the new code **if** it pulls or deploys from the same git/cloud artifacts. Portal/bot/KAOWT hosted apps update from git/Vercel/Azure without the laptop.

---

## 3. Common workflows (agent checklist)

### Portal / Vercel
1. Edit under `src/` (and related).  
2. Commit when Ivan asks.  
3. `git push origin master` (or PR branch) → Vercel project for Everde Operations.  
4. Production note in AGENTS.md: https://everde-operations.vercel.app  

### Teams bot
1. Work in `teams-claude-bot/`.  
2. Deploy with existing Azure / App Service docs under `teams-claude-bot/docs/`.  
3. Do not assume Outlook on this PC.

### KAOWT
1. Follow KAOWT notes in AGENTS.md (Neon, Blob backups, Vercel).  
2. Laptop nightly backup task is optional for PC coding.

### Freight (development only)
1. Edit `scripts/freight/*`, `compose_dashboard_email.py`, overrides, rules under `.cursor/rules/freight-ytd-swing.mdc`.  
2. Do **not** run `register-weekly-publish-tasks.ps1` on the PC unless Ivan explicitly wants a second scheduler.  
3. Email: **draft / change templates only** unless Ivan explicitly says **send**.

### Git safety
- Commit only when Ivan asks.  
- No force-push to `master`.  
- Don’t commit `.env*` or secrets.

---

## 4. Relationship to Remote SSH doc

`docs/CURSOR_REMOTE_FROM_WORKSTATION.md` = work **on** the laptop from the PC (laptop must be on).  

**This doc** = work **on the PC’s own clone** (laptop can be off). Prefer this for Ivan’s stated use: adjustments, Vercel, Neon, git.

---

## 5. Done criteria for first setup chat

Agent should report:

1. Path of the open repo  
2. `origin` URL and branch  
3. Whether `.env.local` / bot env exist (yes/no — not the secret values)  
4. `npm install` done or skipped with reason  
5. Ready for the next development task  

---

*For laptop-bound ops (schedules, COM email send), keep using the agent laptop when it is on. For everything else in this doc, the PC is enough.*
