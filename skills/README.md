# Agent skills

Portable skills for driving this repo.

## ga6-night-chart

Check/operate the overnight watcher with one command:

```bash
bash check.sh
```

### Install

Copy the folder into your agent's skills directory:

```bash
# Claude Code / Claude-compatible agents
mkdir -p ~/.claude/skills
cp -r skills/ga6-night-chart ~/.claude/skills/

# OpenCode (if it uses its own skills dir)
mkdir -p ~/.config/opencode/skills
cp -r skills/ga6-night-chart ~/.config/opencode/skills/
```

Then ask the agent something like *“check the GA6 watcher”* or *“will the GA6 chart be
caught tonight?”* — it will load the skill and run the health check.

The skill is a plain `SKILL.md` with YAML frontmatter (`name`, `description`), so it also works
with any tool that reads Markdown instructions.
