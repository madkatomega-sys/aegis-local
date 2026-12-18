# Module A's game suite: one challenge per game

Design notes for A6m and A7m in [ROADMAP-1.0.md](../ROADMAP-1.0.md). Each game below is a separate
challenge for Aegis to play and to improve at. Each card says what Aegis sees, what it does, how a
run is scored, whether a run can be replayed exactly, and what was checked on 18 December 2026.
Cycle 0 of A7m confirms everything marked "check".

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

## Summary

| Genre | Game | Interface | Exact replay | Ready |
|---|---|---|---|---|
| Reflex | Neverball | Screen and keys | Yes, replay files (`-r`) | Yes |
| Reflex | Chromium B.S.U. | Screen and keys | No seed, no replay | Statistical only |
| Driving | SuperTuxKart | pystk2-gymnasium, state only | Check | Yes |
| Driving | TORCS | Robot plugin; `-r` results-only races | Check | Yes |
| Driving | Speed Dreams | Not documented | Not documented | Reserve |
| Flight | JSBSim | Python module, stepped | Yes | Yes |
| Flight | FlightGear | Screen; telnet property interface | Flight-recorder tapes | Yes |
| Flight | PX4 SITL | MAVLink, lockstep (A3m) | Yes | Anchor |
| Walking | Luanti | Screen and keys; a mod logs ground truth | Fixed world seed; runs not replayable | Yes |
| Walking | Our Godot scenes | Anything we build | Yes | Yes |
| Puzzle | Pingus | Screen and mouse | Yes, demo files | Yes |
| Puzzle | Enigma | Screen and mouse | Not documented | Check |
| Dialogue | *The Intercept* | ink runtime, text and choices | Yes | Yes |
| Dialogue | Our ink stories | ink runtime | Yes | Yes |
| Dialogue | Ren'Py's *The Question* | Screen text | Yes, two choices | Smoke test |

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
- **Score:** the race result, from results-only races started with `torcs -r <race.xml>`.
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
  compared with.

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
- **Sees and does:** anything we expose, run with `--headless` and a fixed physics step.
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
- **Get it:** the ink script (`Assets/Ink/TheIntercept.ink`) from inkle's repository, run on the
  ink runtime (inklecate or inkjs). Unity is not needed. MIT.
- **Checked:** the script itself.

### Our ink stories

- Short stories we write, with every ending and its required choices known. They give dialogue
  tasks with exact answers and let the suite grow without anyone else's content.

### Ren'Py's *The Question* (smoke test)

- 250 lines, two choices, a good and a bad ending. Too small to measure judgment, so it is kept as a
  test of reading a visual novel from the screen alone.
- **Get it:** it ships with the Ren'Py SDK (renpy.org).

## Open points for cycle 0

- Seeds for SuperTuxKart's bots, TORCS's races and JSBSim's turbulence.
- Pixels from SuperTuxKart through the `human` render window.
- FlightGear's property interface, run from a script.
- Pingus demo playback from the command line, and any replay in Enigma.
- Reading Chromium B.S.U.'s score from the screen.
