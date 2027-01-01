<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/img/banner-dark.svg">
    <img alt="Strider" src="docs/img/banner-light.svg" width="100%">
  </picture>
</h1>

**An AI running coach for your Garmin.** Strider builds the plan for your race, puts each workout on your watch, and tells you how every run really went. From 5K to marathon, and you just talk to it.

[Get started](#get-started) &nbsp;·&nbsp; [How it works](docs/how-it-works.md) &nbsp;·&nbsp; [The research](docs/research.md) &nbsp;·&nbsp; [Limits and privacy](docs/limits-and-privacy.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/dashboard-dark.png">
  <img alt="The Strider dashboard: 23 days to a half marathon, pace against goal, the next key session, a readiness check, and this week's runs" src="docs/img/dashboard-light.png" width="100%">
</picture>

<sub>Your training on one page. The runner and races shown here are invented.</sub>

## Just ask

| You say | Strider |
|:--|:--|
| *"Build a plan for my half on April 18."* | Checks that your goal is realistic, then writes the block week by week |
| *"What's my workout today?"* | Checks your recovery and tells you to go, ease off or move it |
| *"I ran today."* | Reads your laps, gives a verdict and updates the dashboard |
| *"Weekly review."* | Compares the week with the plan and adjusts the next one |
| *"It's race week."* | Gives you a pace plan, the forecast and a race-day timeline |
| *"Add a strength program."* | Fits lifting around your runs and tracks your weights |

## A straight answer after every hard run

Strider looks past your average pace. It checks each rep against the target you were given, and says so when you ran too fast.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/session-dark.png">
  <img alt="A threshold session marked Faster than prescribed, with each rep's pace above the target band and heart rate under the cap" src="docs/img/session-light.png" width="100%">
</picture>

## A race goal you've earned

One key session points to your race goal, using a rule written before you run it. You make the final call.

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

**3. Meet your coach.** Make a new, private folder for your training, open Claude Code there and say:

> Set up my running profile.

**4. Name your race.**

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
