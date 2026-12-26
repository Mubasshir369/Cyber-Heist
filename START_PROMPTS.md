# Prompts to paste into Claude Code (one milestone at a time)

Open a terminal in the `cyber_heist` folder, start Claude Code, and paste these in order.
CLAUDE.md, PLAN.md and PROTOCOL.md are read automatically or on request.

## Milestone 1
> Read CLAUDE.md, PLAN.md and PROTOCOL.md. Implement Milestone 1 exactly as described:
> common/ (config, protocol, logger), server/server.py, client/network.py + client/main.py,
> tools/bot_swarm.py, and tests/test_protocol.py. Then run the server with 5 bots for
> 20 seconds and show me the server log. Fix any errors before finishing.

## Milestone 2
> Milestone 1 is done and tested on real laptops. Implement Milestone 2 from PLAN.md
> (map + collision, shooting, data cores with download/carry/drop/return/deliver,
> lobby, match timer, results screen, team chat). Update PROTOCOL.md first.
> Add tests/test_game_rules.py. Update "Current milestone" in CLAUDE.md.

## Milestone 3
> Implement Milestone 3 from PLAN.md: reconnect with session tokens and backoff,
> client interpolation, UDP LAN discovery + server browser, then features 2–9 in order.
> After reconnect is done, simulate a dropped client and show the logs proving resume.

## Useful follow-ups
- "Explain the server's threading model like I'm presenting it in a viva."
- "Audit the code against the six requirements in CLAUDE.md and list any gaps."
- "Write a 1-page report section on our protocol and reliability mechanisms."
