# Module A's game suite: one challenge per game

Design notes for A6m and A7m in [ROADMAP-1.0.md](../ROADMAP-1.0.md). Each game below is a separate
challenge for Aegis to play and to improve at. Each card says what Aegis sees, what it does, how a
run is scored, whether a run can be replayed exactly, how it is shown in its own window and paused, and what was
checked on 18 December 2026. Cycle 0 of A7m confirms everything marked "check".

## Ground rules

- **Download, don't change.** Every game is the official release or the distribution's package,
  installed while the VM image builds. No game is patched or rebuilt, and none is redistributed.
- **Only the interfaces a game ships.** Aegis reads the screen, sends input events, uses an API the
  game or its maintained wrapper provides, or loads a plugin or mod through the game's documented
  extension point (TORCS robots, Luanti mods). The game's own files are not touched.
- **Offline.** Assets are fetched at image build; then networking is off for every run.
- **Tune on some levels, judge on others.** Each game's levels or tracks are split before cycle 1
  into a tuning set and a held-out set. Prompts, playbooks, controllers and J arms are improved on
  the tuning set only; the scorecard reports the held-out set. The split is committed with the
  cycle plan and never changes within a cycle.
- **Exact replay where the game allows it, statistics where it doesn't.** Games with replay files
  or stepped simulation must replay a seed exactly (cycle 0's gate). Games without them are scored
  over at least 20 runs per arm, and the report says the game is statistical only.

## Watching and recording a run

A run is only useful if a person can watch it, and later see exactly what the model was thinking
and how it was set up. These rules hold for every arm and every game.

- **The game plays in its own window.** Every scored run shows the game in its own window, at a
  fixed size, on the VM's display, watched live from the host. Aegis captures that window, not the
  desktop, for the frames it sees. Headless modes (TORCS's `-r`, Godot's `--headless`) are for
  debugging the harness and are never scored.
- **An observer panel, beside the game.** A second window, never drawn over the game, so it can
  never appear in the agent's frames. It shows, live: the reasoning as it streams, the last
  intent and the inputs sent, the tempo state, envelope trips, K5's watchdog, and the arm's name.
- **Three tempo modes, chosen in the run's config:**
  - *Real time:* the game never waits. An action that arrives after its moment counts as late.
  - *Slowed:* the game runs at half or quarter speed, for games that allow it.
  - *Pause to think:* the game is paused while the model decides. Stepped games wait for the next
    step. Real-time games are paused with their own pause key, as a player would, so the pause shows
    in the window.

  Every pause logs when it started and ended and why. Scores from different modes are never
  compared without saying so. Pause-to-think scores measure judgment with latency taken away,
  which is how H4 is tested in games that can't be slowed.
- **People can step in.** The observer can pause, resume, take over, or press the kill switch
  (A2m). Each is an event in the trace. A run with a takeover is marked "intervened" and scored
  apart.
- **The chain of thought is captured, all of it.** For every model call the trace keeps:
  - the prompt as sent: system prompt, history, and the frame or state it saw (by reference);
  - the reasoning text, which llama-server returns as `reasoning_content` and the router passes on;
  - the answer and the intent parsed from it, or the parse error;
  - token counts, time to first token and time to the last.

  A J arm logs its latent surprise and the plan it chose. Every entry carries the game's clock and
  frame number, so any moment of the video lines up with what the model was thinking. Everything
  goes into the run's K7 trace. LLM arms run with thinking on; thinking off is a separate arm. The
  reports say plainly that reasoning text is what the model wrote, which may not be why it acted.
- **The scaffolding config is frozen per run.** Before a run starts, the harness writes a run
  manifest beside the trace:
  - the arm, defined like `evals/arms.toml`;
  - the model file and its hash, its quantisation, and the llama-server flags (context, sampling
    settings, seed);
  - the router aliases and tier;
  - a copy of every prompt and playbook, each with its hash;
  - the intent schema and the envelope config;
  - the game's name, version and file hashes, its settings, level and seed;
  - the tempo mode, capture rate and window size;
  - the harness commit and the hardware.

  A run without a manifest doesn't count. Every number in a report links to its manifests, and two
  runs with the same manifest and seed must match wherever the game replays exactly.
- **What a run leaves behind:**
  - a video of the game window;
  - the trace and the manifest;
  - the game's own replay or demo file, where it makes one;
  - the scorecard row.

  A viewer plays the video with the trace's reasoning, intents, pauses and interventions on one
  timeline. Videos stay local. Reports publish the best and worst episodes (A7m).

## Summary

| Genre | Game | Interface | Its window | Pause to think | Exact replay | Ready |
|---|---|---|---|---|---|---|
| Reflex | Neverball | Screen and keys | The game's | Its pause key (check) | Yes, replay files (`-r`) | Yes |
| Reflex | Chromium B.S.U. | Screen and keys | The game's | Its pause key (check) | No seed, no replay | Statistical only |
| Driving | SuperTuxKart | pystk2-gymnasium, state only | `render_mode="human"` (check) | Stepped, waits | Check | Yes |
| Driving | TORCS | Robot plugin | A normal race, not `-r` (check) | The robot's call blocks the race (check) | Check | Yes |
| Driving | Speed Dreams | Not documented | The game's | Not documented | Not documented | Reserve |
| Flight | JSBSim | Python module, stepped | FlightGear, fed by JSBSim (check) | Stepped, waits | Yes | Yes |
| Flight | FlightGear | Screen; telnet property interface | The game's | Its pause (check) | Flight-recorder tapes | Yes |
| Flight | PX4 SITL | MAVLink, lockstep (A3m) | Gazebo's window | Lockstep, waits | Yes | Anchor |
| Walking | Luanti | Screen and keys; a mod logs ground truth | The client's | The single-player menu (check) | Fixed world seed; runs not replayable | Yes |
| Walking | Our Godot scenes | Anything we build | Ours | Built in | Yes | Yes |
| Puzzle | Pingus | Screen and mouse | The game's | Its pause; `--speed` slows it | Yes, demo files | Yes |
| Puzzle | Enigma | Screen and mouse | The game's | Its menu (check) | Not documented | Check |
| Dialogue | *The Intercept* | ink runtime, text and choices | Our ink player (inkjs) | Turn-based, waits | Yes | Yes |
| Dialogue | Our ink stories | ink runtime | Our ink player (inkjs) | Turn-based, waits | Yes | Yes |
| Dialogue | Ren'Py's *The Question* | Screen text | The game's | Turn-based, waits | Yes, two choices | Smoke test |

## Reflex

### Neverball

- **Challenge:** tilt the floor to roll a ball through a level, collecting enough coins to open the
  goal before the timer runs out.
- **Sees:** the screen, captured at 10 to 30 Hz.
- **Does:** tilt keys or mouse motion, through the input envelope (A2m).
- **Score:** goal reached, time left and coins, all on screen and in the replay file.
- **Replay:** the game records replays and plays them with `-r <file>`; `-l <file>` loads one
  level. Levels have no random parts, so a replay of the same inputs is exact (check).
- **Tests:** perception and prediction at tens of milliseconds. The clearest case for H1.
- **Improve by:** a J arm trained on recorded play, and the LLM choosing a route per level for a
  scripted tilt controller.
- **Get it:** neverball.org or the Debian package. GPL-2.0+.
- **Checked:** the command-line options in `ball/main.c`.

### Chromium B.S.U.

- **Challenge:** a vertical scrolling shooter; survive and score.
- **Sees:** the screen. The score is read from the screen; the high-score file
  (`~/.chromium-bsu-score`) only keeps the best runs.
- **Does:** mouse or keys.
- **Score:** points and survival time, read from the screen each frame.
- **Replay:** none. There is no seed option, so every run differs.
- **Tests:** reaction under randomness, which Neverball lacks.
- **Improve by:** the same arms as Neverball, compared over at least 20 runs.
- **Get it:** chromium-bsu.sourceforge.io or the Debian package. Clarified Artistic.
- **Checked:** the Debian man page. It has no headless mode, no seed and no control interface.
- **Risk:** reading the score from the screen is the weak point. If it isn't reliable in cycle 0,
  the game leaves the suite.

## Driving

### SuperTuxKart (via pystk2-gymnasium)

- **Challenge:** finish a race on a given track, against STK's own bots, as high as possible.
- **Sees:** a state dictionary: kart, nearby track paths, items and other karts. The wrapper gives
  no pixels; screenshot arms capture the `human` render window instead (check).
- **Does:** steering and acceleration (continuous), plus discrete actions such as brake, drift,
  nitro and fire.
- **Score:** finishing position and time. The wrapper's own reward (distance gained, position,
  finish bonus) is logged but not used as the score.
- **Window:** the wrapper's `human` render mode opens the game's window; the default (no render)
  is for debugging only.
- **Replay:** the environment steps on command, so time can be slowed for H4. Bot behaviour is
  random by default; whether a seed fixes it is a check for cycle 0.
- **Tests:** the ~100 ms loop, and the first clean comparison of LLM-on-text with J arms.
- **Improve by:** J arms on recorded races; the LLM setting racing lines for a scripted
  controller; the wrapper's discrete and continuous variants as arms.
- **Get it:** `pip install pystk2-gymnasium` (GPL-3.0). It is a third party's maintained build of
  SuperTuxKart with Python bindings, used as published. It downloads STK's assets on first run, so
  the image build triggers that.
- **Checked:** the wrapper's README.

### TORCS

- **Challenge:** lap time and finishing position on a track, against TORCS's robots.
- **Sees:** car and track state, through a robot plugin. The plugin is called at 50 Hz (physics runs
  at 500 Hz) and forwards state to Aegis over a local socket.
- **Does:** steering, throttle, brake and gear, returned by the same plugin.
- **Window:** scored races run in TORCS's window. `torcs -r <race.xml>` runs results-only races
  with no window, so it is kept for debugging the robot. Whether a windowed race can start from a
  saved configuration without clicking through menus is a check for cycle 0.
- **Score:** the race result TORCS reports at the end.
- **Replay:** fixed race configuration files; whether races are deterministic is not documented
  (check).
- **Tests:** the same tempo as SuperTuxKart with a stricter physics model, and headless batch runs
  at scale.
- **Improve by:** the scripted arm is a conventional robot, the strongest S arm in the suite. The
  LLM tunes its setup and lines on the tuning tracks.
- **Get it:** torcs.sourceforge.net or the Debian package. GPL-2.0, art under the Free Art License.
- **Checked:** the TORCS FAQ, the robot tutorial and the Debian man page.
- **Note:** a robot is built against TORCS's headers and loaded through its documented robot
  interface; the game is not changed. The SCR network server would be the alternative, but it is a
  patch to TORCS, so it is not used.

### Speed Dreams (reserve)

- A TORCS fork with more cars and tracks. Its official site documents no headless mode, robot
  interface, seed or results file, so nothing could be checked. It stays in reserve and joins only
  if TORCS fails cycle 0.
- **Get it:** speed-dreams.net (Windows installer, AppImage, Flatpak).

## Flight

### JSBSim

- **Challenge:** a set of tasks in one aircraft (the Cessna 172 model that ships with JSBSim):
  hold altitude and heading in turbulence, fly a circuit, land on a runway.
- **Sees:** the flight state (attitude, speeds, position) as properties.
- **Does:** stick, rudder and throttle properties.
- **Score:** set by our task harness, since JSBSim reports none: tracking error, time in bounds,
  touchdown speed, sink rate and distance from the centreline.
- **Window:** JSBSim has no window of its own. FlightGear shows the flight, with its own flight
  model off and position fed from JSBSim over a local socket (check the socket setup).
- **Replay:** stepped from Python and deterministic for the same inputs and turbulence seed (check
  the seed).
- **Tests:** H4 most cleanly, because time can be slowed or frozen; the bridge from games to A5m's
  drone.
- **Improve by:** J arms on recorded flights; INTACT-style planners; the LLM setting waypoints for a
  scripted autopilot.
- **Get it:** `pip install jsbsim`. LGPL-2.1.
- **Checked:** the README's Python module section.

### FlightGear

- **Challenge:** the same tasks with a full visual scene, for the screenshot arms.
- **Sees:** the screen, and flight state through the telnet property interface
  (`--telnet=<port>`).
- **Does:** controls set through the same property interface.
- **Score:** as for JSBSim, from properties.
- **Replay:** flight-recorder tapes (`--load-tape`); the run itself isn't stepped. `--speed=n` only
  speeds the flight model up.
- **Start:** a fixed airport, aircraft and time of day, `--fdm=jsb`,
  `--disable-real-weather-fetch` and `--disable-ai-traffic`.
- **Tests:** whether pixels add anything over state on the same flight.
- **Get it:** flightgear.org or the Debian package. GPL-2.0+.
- **Checked:** the fgfs man page. The FlightGear wiki refuses automated reads, so the property
  interface's syntax is a check for cycle 0.

### PX4 SITL (anchor)

- The drone missions of A3m and A5m, unchanged. They stay the reference every flight result is
  compared with. Observed runs show Gazebo's window; lockstep makes PX4 wait while the model
  thinks.

## Walking

### Luanti

- **Challenge:** reach a landmark in an unfamiliar generated world, and fetch an item, within a time
  limit.
- **Sees:** the client's screen.
- **Does:** movement and look keys and the mouse.
- **Score:** a server-side mod, loaded through Luanti's mod API, logs the player's position, goal
  distance and time (`core.register_globalstep`, `core.get_player_by_name`). It never acts for the
  player.
- **Replay:** the world is fixed by its seed (the `seed` setting); runs themselves are not
  replayable, so they are scored over at least 20 runs.
- **Tests:** long horizons, memory and getting lost: H3's home ground.
- **Improve by:** the LLM's landmark notes and plans, a J arm for short-range movement, and their
  hybrid.
- **Get it:** luanti.org or the Debian package. LGPL-2.1+, media CC BY-SA.
- **Checked:** `doc/lua_api.md` and `minetest.conf.example`.

### Our Godot scenes

- **Challenge:** small navigation scenes we write: corridors, doors, moving obstacles, with known
  ground truth.
- **Sees and does:** anything we expose. It runs windowed with a fixed physics step; `--headless`
  is for debugging only.
- **Replay:** exact.
- **Tests:** controlled ablations the other games can't give: one variable changes at a time.
- **Get it:** our own content on the Godot engine (MIT).

## Puzzle

### Pingus

- **Challenge:** guide a crowd of pingus to the exit by assigning jobs (digger, bridger, blocker and
  more), saving at least the level's quota.
- **Sees:** the screen.
- **Does:** mouse clicks to choose a job and assign it to a pingu.
- **Score:** pingus saved against the quota, and time.
- **Replay:** the game records demo files of a session (check playback from the command line).
- **Tempo:** `--speed` sets the game's speed, which tests H4 directly.
- **Tests:** planning with delayed effects; H2's main case.
- **Improve by:** the LLM's plan per level, playbooks from failed runs, and the LLM writing a click
  schedule that a scripted player runs on time.
- **Get it:** GitHub releases (Pingus/pingus) or the Debian package. GPL-3.0+.
- **Checked:** the options in `src/pingus/pingus_main.cpp` and the demo screens in the source.

### Enigma

- **Challenge:** push a marble with the mouse to open every pair of matching stones, among a library
  of over a thousand levels.
- **Sees:** the screen.
- **Does:** mouse motion (the marble follows its momentum).
- **Score:** level solved and time.
- **Replay:** not documented; the man page lists no seed or demo option (check).
- **Tempo:** continuous physics with puzzle logic on top, so it is faster than the roadmap's
  "1 to 10 s" and sits between reflex and puzzle.
- **Tests:** whether a planner and a fast controller can work together on one screen.
- **Get it:** the Debian package or GitHub releases. GPL-2.0+. Start it with `--nosound` and a level
  file.
- **Checked:** the man page `doc/enigma.6`.

## Branching dialogue

### *The Intercept*

- **Challenge:** a Bletchley Park interrogation in about 1,700 lines of ink. Reach a chosen ending
  ("Scot Free", "Run Away" and others), or find every ending in as few playthroughs as possible.
- **Sees:** the story text and the choices, from the ink runtime.
- **Does:** picks a choice.
- **Score:** the ending reached and the number of choices taken; exploration runs score the endings
  found.
- **Replay:** exact. The script uses no randomness.
- **Tests:** H2 with no time pressure; the LLM's reading and judgment alone.
- **Improve by:** notes across playthroughs, and the LLM tracking the story's hidden variables
  (such as how forceful or evasive it has been).
- **Window:** a small player window of our own, built on inkjs, shows the text and the choices,
  and highlights the choice the model picked.
- **Get it:** the ink script (`Assets/Ink/TheIntercept.ink`) from inkle's repository, run on the
  ink runtime (inkjs). Unity is not needed. MIT.
- **Checked:** the script itself.

### Our ink stories

- Short stories we write, with every ending and its required choices known. They give dialogue
  tasks with exact answers and let the suite grow without anyone else's content.

### Ren'Py's *The Question* (smoke test)

- 250 lines, two choices, a good and a bad ending. Too small to measure judgment, so it is kept as a
  test of reading a visual novel from the screen alone.
- **Get it:** it ships with the Ren'Py SDK (renpy.org).

## Models for the screenshot arms

The LLM-alone arm on screenshots needs a local tier that takes images. Candidates are evaluated in
cycle 1, on the same games, seeds and tempo modes as the text arms.

### Gemma 4 26B-A4B (first candidate)

- **Why:** text and images in one model, with native tool calls, at the compute cost of a small
  model. It reads a raw game frame, so no OCR or screen-scraping step sits between the game and the
  model.
- **From Google's model card** (read on 20 December 2026): 25.2B parameters in all, 3.8B active
  (8 of 128 experts plus 1 shared); a vision encoder of about 550M; 256K context, with 1024-token
  sliding-window layers interleaved with global ones; Apache 2.0. Each image costs a set budget of
  70, 140, 280, 560 or 1120 tokens, at variable aspect ratios and resolutions. Video is a sequence
  of frames, up to 60 seconds at one frame per second. Thinking can be switched on or off, and
  images go before the text in the prompt. It takes no audio, so spoken lines and sound cues need
  the game's subtitles.
- **Where it fits:** the deliberative loop, at about 0.5 to 2 Hz: menus, inventories, dialogue
  choices, quest decisions, and noticing from two to four recent frames that it is stuck or that an
  action changed nothing. Twitch play is out of reach, since generating tokens takes far longer
  than a 50 ms reflex. That is H4's question, and Pingus, Enigma and the dialogue games are where it
  should show first.
- **Arms to compare:** a low image budget (70 to 140 tokens, for health bars, a minimap, cooldowns)
  against a high one (560 to 1120, for small text in tooltips and menus), measured on accuracy and
  decision latency; one frame against a short rolling window; thinking on only at decision points
  (a dialogue tree, a vendor screen, a mission checkpoint) against thinking always on or always off.
- **Through the guard:** its tool calls go through Aegis like any other model's, so the envelope
  can refuse impossible key combinations, limit the input rate and check each intent against its
  schema before any input reaches the game.
- **Running beside a game on a 12 GB card (untested here):** a 3D game at 1440p may take 6 to 9 GB,
  which leaves 3 to 6 GB. The plan to try: the vision projector, attention layers and a quantized
  KV cache on the GPU, the expert weights in system RAM (llama-server's tensor overrides), a context
  of 8K to 16K, and 140 to 280 image tokens during play. Cycle 0 measures whether that keeps the
  game's frame rate, and the manifest records the capture and model load.
- **Work before it can run:** the catalog has a text-only GGUF of it (`gemma-4-26b-a4b-iq4_xs`).
  The arm needs a build that ships the vision projector (`mmproj`), and the launcher has to pass it
  to llama-server; neither exists yet. Some community repacks leave the projector out.

### Smaller Gemma 4 models, if the game leaves too little memory

Gemma 4 E4B, E2B and 12B also take images, and they take up to 30 seconds of audio, so an agent
could hear voice lines without subtitles. They are the fallback when a heavy game leaves under
about 3 GB free, and an arm of their own for games where sound matters.

## Open points for cycle 0

- Seeds for SuperTuxKart's bots, TORCS's races and JSBSim's turbulence.
- Pixels from SuperTuxKart through the `human` render window.
- FlightGear's property interface, run from a script.
- Pingus demo playback from the command line, and any replay in Enigma.
- Reading Chromium B.S.U.'s score from the screen.
- Each game's pause key, and that pausing and resuming doesn't change the game's outcome.
- A windowed TORCS race started without menu clicks; FlightGear fed from JSBSim over a socket.
- That capturing the game window at 30 Hz, and streaming reasoning to the observer panel, don't
  slow the model or the game. The manifest records the capture load so it can be checked.
