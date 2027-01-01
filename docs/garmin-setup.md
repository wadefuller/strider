# Connecting Garmin

Strider talks to Garmin through [Taxuspt/garmin_mcp](https://github.com/Taxuspt/garmin_mcp), an open-source MCP server (MIT license). It is a separate project that you install; none of its code is included here.

## 1. Sign in once

```bash
uvx --python 3.12 --from git+https://github.com/Taxuspt/garmin_mcp garmin-mcp-auth
```

Your email, password and any MFA code go to Garmin from your machine. Tokens are saved in `~/.garminconnect` and last about six months.

## 2. Add the server to Claude

In a terminal:

```bash
claude mcp add --scope user garmin -- uvx --python 3.12 --from git+https://github.com/Taxuspt/garmin_mcp garmin-mcp
```

Or add it to your Claude configuration by hand. No credentials go in this file:

```json
{
  "mcpServers": {
    "garmin": {
      "command": "uvx",
      "args": ["--python", "3.12", "--from", "git+https://github.com/Taxuspt/garmin_mcp", "garmin-mcp"]
    }
  }
}
```

## 3. Check it

Restart Claude and ask *"What was my last run?"*

## Keep it from stalling

The connection is the weakest part of the system: the server runs on your computer, so it stops when the computer sleeps, and a tool call can wait unseen on an approval prompt.

### Pre-approve the read-only tools

In your training folder's `.claude/settings.json`:

```json
{
  "permissions": {
    "allow": [
      "mcp__garmin__get_activities_by_date", "mcp__garmin__get_activity_splits",
      "mcp__garmin__get_activity_typed_splits", "mcp__garmin__get_activity",
      "mcp__garmin__get_activity_weather", "mcp__garmin__get_hrv_trend",
      "mcp__garmin__get_hrv_data", "mcp__garmin__get_sleep_summary_range",
      "mcp__garmin__get_rhr_day", "mcp__garmin__get_training_readiness",
      "mcp__garmin__get_recovery_time_remaining", "mcp__garmin__get_vo2max_trend",
      "mcp__garmin__get_lactate_threshold", "mcp__garmin__get_user_profile",
      "mcp__garmin__get_unit_system", "mcp__garmin__get_scheduled_workouts",
      "mcp__garmin__get_workout_by_id"
    ]
  }
}
```

Leave the write tools (`upload_workout`, `schedule_workout`, `unschedule_workout`) on ask until you trust the setup.

### Keep the data fresh

Schedule a daily sync so the dashboard is never more than a day old. The dashboard says so in red when its data is older than 26 hours. Ask Claude to schedule it, or on a Mac use [the refresh that runs without Claude](auto-refresh.md).

### When Garmin can't be reached

Claude stops and asks for a screenshot of the lap table instead. It does not update anything from a guess.

The exact tools Strider calls, and the fallback procedure, are in [reference/garmin.md](../reference/garmin.md).
