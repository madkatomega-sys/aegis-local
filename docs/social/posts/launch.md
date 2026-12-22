---
evidence: README.md, docs/ROADMAP-1.0.md, docs/design/game-suite.md
media: the robot go-kart image, 1200 x 675, then pin the first post to the profile
alt: 3D action render of a blue-and-white robot in a number 01 go-kart jumping a hilly race track with blue exhaust flames, dodging banana peels while explosions erupt behind it. Image generated with Gemini AI.
---
Can a local AI act smart in a world that moves, on a single 12 GB RTX 4070?

I'm building aegis-local in the open to find out. The harness works today. Next come simulated drones and offline games, with every win and flop published alongside the code.
---
What is aegis-local? A deterministic harness for local AI on Windows 11 and Linux: constrained output, an MCP tool firewall, and sandboxed verifiers.

0.6 is out, in alpha. 0.7 plans VRAM budgets and a watchdog. Games and drones are planned for 0.9, simulation only.
---
Fast control can't wait on an LLM, or on a guard that logs every tick.

So the design splits them. The guard sees only intents: waypoints, objectives. Underneath sits a hard envelope: geofence and failsafes for drones, allowed keys, a focus check and a kill switch for games.
---
The models, on one 12 GB card plus system RAM:

- Deciding: Qwen4-35B-A3B, which already runs at about 46 tokens/s
- Seeing the screen: Gemma 4 26B-A4B is the first candidate
- Reflexes: a ~15M-parameter JEPA world model, kept only if it beats a plain baseline
---
The test bench: PX4 and Gazebo drones, plus open-source games in six genres, starting with one game.

The test I most want to run: slow the game to half or quarter speed. If scores jump, the model was late, not wrong.

Wins, ties and flops all get published.
---
If you like local AI, safety engineering or sim drones, come build with me. Ideas, GPU profiles and test results are welcome. Code too: ask for contributor access first, it's one short issue.

https://github.com/madkatomega-sys/aegis-local
https://madkatomega.blog/projects/aegis-local/
