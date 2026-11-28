# Light Cycles

A 4-player light-cycle arena game for the terminal, in the style of Tron, played over a LAN. Pure Python 3 standard library (curses + asyncio). It runs on Linux and macOS and needs nothing installed.

## Quick start

On the host machine:

```
python3 -m lightcycles host --name Jon
```

The lobby shows the exact command other players should run, for example:

```
python3 -m lightcycles join 192.168.1.20 --name Alice
```

Up to 4 people can ride. Extra connections, or anyone using `--spectate`, watch as spectators.

## Lobby (host controls)

| Key     | Action                                                     |
|---------|------------------------------------------------------------|
| `b`     | Fill every empty slot with a Medium bot                    |
| `1`–`4` | Cycle that slot: empty → easy → medium → hard → empty      |
| `t`     | Toggle vanishing trails (on by default)                    |
| `p`     | Toggle the boost pickup (on by default)                    |
| `+`/`-` | Change the number of round wins needed to take the match   |
| `Enter` | Start the match (needs at least 2 riders)                  |
| `q`     | Quit (this ends the game for everyone)                     |

## In the game

| Key                | Action                                             |
|--------------------|----------------------------------------------------|
| Arrows / WASD      | Steer (you can queue two quick turns)              |
| Space (tap/hold)   | Boost: double speed while the meter lasts          |
| `q`                | Quit                                               |

There is one boost pickup (◆) somewhere in the arena at any time. Ride over it to refill your boost meter. A new one appears in a random spot 2 seconds after it's grabbed. Medium and hard bots go after it when they're low on boost.

With **vanishing trails** (the default), a rider's trail disappears the moment they crash, which opens up the arena for everyone still alive.

A cycle crashes if it hits a wall, any trail, or another cycle's head. The last cycle alive wins the round. The first rider to reach the target number of round wins takes the match, and then everyone returns to the lobby. If a player disconnects mid-match, their cycle crashes and a Medium bot takes their slot from the next round.

## Options

```
python3 -m lightcycles host [--name N] [--port 7777] [--width 76] [--height 34]
                            [--rounds 5] [--spectate] [--headless] [--demo easy|medium|hard]
                            [--keep-trails] [--no-pickup]
python3 -m lightcycles join HOST [--name N] [--port 7777] [--spectate]
```

* The arena is a fixed size for everyone. The default 76×34 needs a terminal of at least **78×38**. A smaller arena (e.g. `--width 60 --height 20`) suits smaller terminals.
* `--headless` runs a dedicated server with no UI. The first player who joins becomes the lobby host.
* `--demo hard` runs a headless server that loops bot-only matches forever. Watch with `join <ip> --spectate`.

## Network notes

The game uses TCP port 7777 (change it with `--port`). If others can't connect, open the port on the host's firewall, for example `sudo ufw allow 7777/tcp`.

## Tests

```
python3 -m unittest discover tests
```
