<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/img/banner-dark.svg">
    <img alt="Strider" src="docs/img/banner-light.svg" width="100%">
  </picture>
</h1>

**An AI running coach that knows your training.** Strider reads your Garmin, tells you what to run today, and gives you an honest take on how it went. Pick a race, from 5K to marathon, and it coaches you all the way to the start line.

[Get started](#get-started) &nbsp;·&nbsp; [How it works](docs/how-it-works.md) &nbsp;·&nbsp; [The research](docs/research.md) &nbsp;·&nbsp; [Limits and privacy](docs/limits-and-privacy.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/dashboard-dark.png">
  <img alt="The Strider dashboard: 23 days to a half marathon, pace against goal, the next key session, a readiness check, and this week's runs" src="docs/img/dashboard-light.png" width="100%">
</picture>

<sub>Your training on one page. The runner and races shown here are invented.</sub>

## Talk to your coach

| You say | Your coach |
|:--|:--|
| *"What's my workout today?"* | Checks your recovery and tells you to go, ease off or move it |
| *"I ran today."* | Reads your laps and tells you how it really went |
| *"My calf keeps getting worse."* | Tells you to back off and see a clinician |
| *"Remember, no runs on Thursdays."* | Keeps it in mind from then on |
| *"How was my week?"* | Compares it with the plan and adjusts the next one |
| *"I want to run a half in April."* | Checks your goal is realistic, then builds your plan |
| *"Add a strength program."* | Fits lifting around your runs and tracks your weights |

## Honest feedback on every hard run

A good coach notices when you went out too fast. Strider checks every rep against your target and your heart rate, then tells you straight.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/session-dark.png">
  <img alt="A threshold session marked Faster than prescribed, with each rep's pace above the target band and heart rate under the cap" src="docs/img/session-light.png" width="100%">
</picture>

## An honest goal for race day

No wishful thinking. A key workout shows what you're ready for, using a rule set before you run it. You make the final call.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/decision-dark.png">
  <img alt="A chart of the decision session landing in the 1:38:00 goal zone, beside the rule for each possible goal" src="docs/img/decision-light.png" width="100%">
</picture>

## Get started

You'll need a Garmin watch, [Claude Code](https://claude.com/claude-code), [uv](https://docs.astral.sh/uv/) and Python 3.9 or newer.

**1. Connect Garmin.** Run these in a terminal. The first signs you in; the second lets Claude read your runs.

```bash
uvx --python 3.12 --from git+https://github.com/Taxuspt/garmin_mcp garmin-mcp-auth
```

```bash
claude mcp add --scope user garmin -- uvx --python 3.12 --from git+https://github.com/Taxuspt/garmin_mcp garmin-mcp
```

**2. Install Strider.** Run these inside Claude Code.

```
/plugin marketplace add wadefuller/strider
```

```
/plugin install strider@strider
```

**3. Meet your coach.** Make a new, private folder for your training, open Claude Code there and say hello with:

> Set up my running profile.

**4. Tell it what you're training for.**

> Build a plan for the Lakeside Half on April 18. I'd like to break 1:40. I can run Tuesday, Wednesday, Friday and Sunday.

You see the whole plan first. Nothing goes on your watch until you approve it.

Stuck, or want fewer approval prompts? See [Connecting Garmin](docs/garmin-setup.md).
Just looking? Download this repository and open `dashboard/index.html`.

## Good to know

- **It's for healthy adults who already run.** It isn't a beginner program, and it isn't medical advice.
- **Your training files live on your computer.** Claude reads them to coach you. They hold health data, so keep that folder out of public repositories.
- **It's early.** Strider was developed over one real half-marathon block. Treat the 5K, 10K and marathon plans as a first draft.
- **The Garmin connection is unofficial.** It can break without notice, and Strider isn't affiliated with Garmin or Anthropic.

More in [Limits, privacy and safety](docs/limits-and-privacy.md).

## Go deeper

| Read | To learn |
|:--|:--|
| [How it works](docs/how-it-works.md) | What the files, skills and commands do |
| [Connecting Garmin](docs/garmin-setup.md) | How to set up, approve tools once and fix problems |
| [Training method](docs/methodology.md) | How every session is chosen |
| [Metrics](docs/metrics.md) | What each number means and what it changes |
| [The research](docs/research.md) | The studies behind the rules, and what's only a rule of thumb |
| [Automatic refresh](docs/auto-refresh.md) | How to keep the dashboard current without asking |
| [Coaching tests](evals/README.md) | How Strider compares with Claude on its own |
| [Examples](examples/README.md) | What two complete training blocks look like |

---

<sub>[![ci](https://github.com/wadefuller/strider/actions/workflows/ci.yml/badge.svg)](https://github.com/wadefuller/strider/actions/workflows/ci.yml) &nbsp; [MIT license](LICENSE). Built on [garmin_mcp](https://github.com/Taxuspt/garmin_mcp) and [python-garminconnect](https://github.com/cyberjunky/python-garminconnect). The single athlete profile was inspired by Jamie's `training-intel` plugin.</sub>
