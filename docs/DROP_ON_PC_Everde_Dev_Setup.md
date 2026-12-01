# DROP THIS FILE ON YOUR PC — Everde Cursor setup

**How to use (easiest):**
1. Copy this single file to your workstation PC (Desktop is fine).
2. Open Cursor on the PC.
3. Start a new chat and attach / `@` this file (or paste its full contents).
4. Say: **Follow this file.**

That is enough. The agent should clone the repo, open it, and wait for your next task.

---

## Instructions for the Cursor agent (follow exactly)

You are setting up **Everde AI Operations** development on Ivan’s **workstation PC**. The agent laptop may be **off**. Scheduled PowerShell jobs are **not** required on this PC.

### Do this now

1. Clone (if not already present):
   ```powershell
   cd $env:USERPROFILE
   if (-not (Test-Path .\everde-ai-operations\.git)) {
     git clone https://github.com/ivaneverde/EverdeOperations.git everde-ai-operations
   }
   cd everde-ai-operations
   git checkout master
   git pull
   ```
2. Confirm:
   - `git remote -v` → `https://github.com/ivaneverde/EverdeOperations.git`
   - branch `master`
3. Open / work in: `everde-ai-operations` (prefer moving the Cursor workspace root there if tools allow).
4. Read in-repo: `AGENTS.md`, `.cursor/rules/`, and `docs/CURSOR_PC_DEV_SETUP.md` (more detail after clone).
5. Run `npm install` at repo root if `node_modules` is missing.
6. Check for secrets without printing values: does `.env.local` exist? Does `teams-claude-bot` have an env file? If missing, list what’s needed and ask Ivan — do not invent secrets.
7. Report: folder path, remote URL, branch, env files present yes/no, then **stop and wait** for the next development task.

### In scope on this PC

- Code edits for portal, Freight scripts/email **templates**, Teams bot, KAOWT, WCRO UI/docs
- `git` commit/push when Ivan asks
- Vercel / Neon / Azure bot deploy as documented in the repo
- Drafting email copy; **never send** email unless Ivan explicitly says to send in that turn

### Out of scope on this PC

- Registering or depending on `Everde-*` Task Scheduler jobs
- Requiring Outlook / Excel COM / laptop-only UNC for normal coding
- Using a Desktop zip as source of truth (git clone only)

### Repo facts

| Item | Value |
|------|--------|
| GitHub | `https://github.com/ivaneverde/EverdeOperations.git` |
| Branch | `master` |
| Folder name | `everde-ai-operations` |
| Portal (prod) | https://everde-operations.vercel.app |
| Laptop role | Unattended schedules only; optional for this PC workflow |

### After setup — short prompt Ivan can reuse

```
Follow DROP_ON_PC_Everde_Dev_Setup.md if needed. Repo everde-ai-operations, master, PC dev mode.
Continue with: <task>
```

---

*Source copy also lives in the repo at `docs/DROP_ON_PC_Everde_Dev_Setup.md` after you pull. The Desktop copy can stay as your one-file bootstrap.*
