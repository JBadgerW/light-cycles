# Light Cycles

A 4-player light-cycle arena game for the terminal, in the style of Tron, played over a LAN. Pure Python 3 standard library (curses + asyncio). It runs on Linux and macOS and needs nothing installed.

![Four bots mid-round, with the packet inspector open beside the arena](docs/screenshot.png)

*Four hard bots mid-round, watched by a spectator with the Packets view open: the live JSON "tick" messages the server sends 20 times a second.*

## Getting the game

With git:

```
git clone https://github.com/JBadgerW/light-cycles.git
cd light-cycles
./lightcycles check
```

Without git (e.g. a minimal Debian install):

```
wget https://github.com/JBadgerW/light-cycles/archive/refs/heads/main.tar.gz
tar xzf main.tar.gz
cd light-cycles-main
./lightcycles check
```

Run every command from inside that folder. `check` confirms the terminal and network are ready (see [Old Chromebooks](#old-chromebooks--the-linux-text-console) below).

## Quick start

From inside the game's folder, type:

```
./lightcycles
```

(The `./` means "the program in this folder".)

A menu opens. Pick **Host a game** on one machine, and **Join a game** on the others, then type the host's IP address into the four boxes. The host's menu and lobby both show that address. The first three parts are usually already filled in with your own network's, so you often only need to type the last one. `↑`/`↓` moves between fields, `←`/`→` changes a setting, `Enter` starts, and `Esc` quits. The menu remembers your choices for next time, and you come back to it when a game ends.

The main screens only ask for what everyone needs. Type `oo` for the **Options** pop-up, which has everything else:

* **Characters**: the character set for drawing. *Auto* picks Unicode, then Console, then ASCII, from the terminal type and text encoding. Change it if the arena shows boxes or question marks.
* **When hosting**: trails (vanish on crash, the default, or stay), the boost pickup (on by default), and the arena size (auto-fit by default).
* **Tools**: *Check terminal*, *Bot speed test*, and *Start bot demo server* (see [Old Chromebooks](#old-chromebooks--the-linux-text-console) and [Options](#options) below).

`Esc` or `oo` again closes the pop-up.

You can also skip the menu. On the host machine:

```
./lightcycles host --name Hektor
```

The host's lobby shows the IP address others join with. To join from the command line:

```
./lightcycles join 192.168.1.20 --name Helen
```

Every rider, player or bot, is named after a character from the *Iliad* (Achilleus, Hektor, Helen, Athene, …, spelled as in Lattimore's translation). In the menu you pick yours from the list; on the command line, `--name` takes any name from it, in any capitalization, and without `--name` you get a random one. A fixed list keeps names readable and classroom-friendly. If someone already has your name, the server gives you a free one and your lobby says so.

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
| `Tab`              | Switch info view (network / traffic / packets / stats) |
| `i`                | Full-screen info view (and back)                   |
| `f` / `z`          | Packets view: change filter / freeze the feed      |
| `ggg` (host)       | "Go! Go! Go!": once only bots are left riding, run the rest of the round at 4× speed |
| `q`                | Quit                                               |

There is one boost pickup (◆) somewhere in the arena at any time. Your boost meter does not recharge on its own: ride over a pickup to refill it to full. A new one appears in a random spot 2 seconds after it's grabbed. Medium and hard bots go after it when they're low on boost.

With **vanishing trails** (the default), a rider's trail disappears the moment they crash, which opens up the arena for everyone still alive.

A cycle crashes if it hits a wall, any trail, or another cycle's head. The last cycle alive wins the round. The first rider to reach the target number of round wins takes the match, and then everyone returns to the lobby. If a player disconnects mid-match, their cycle crashes and a Medium bot takes their slot from the next round.

## The info panel (for teaching)

When there's room, a panel sits beside the arena and the lobby. On smaller screens, press `i` for a full-screen version. `Tab` switches between four views:

* **Network**: the server's IP:port and hostname; this client's local address and the address the server sees; ping and jitter. For every connection it shows IP:port, MAC address (from the host's ARP table), ping and hostname.
* **Traffic**: messages and bytes per second each way, average message size and totals for this client, plus what the server sends to and receives from each connection. It also shows how much of each 50 ms tick the server spends working.
* **Packets**: the actual JSON messages this client sends (`>` or `→`) and receives (`<` or `←`). `f` cycles the filter (all / no ticks / sent only) and `z` freezes the feed so you can read it.
* **Stats**: per rider for the current round: cells ridden, turns, seconds of boost, pickups, time alive and how they crashed.

Things worth pointing out in class:

* **Ports.** Every player connects to the same server port (7777), but each connection gets its own random *client port*. That's how one server keeps four conversations apart.
* **Loopback.** The host's own client connects to `127.0.0.1`, a loopback address that never leaves the machine. Its ping is close to zero.
* **Names vs. addresses.** Cloned Chromebooks often share one hostname, but every one has its own IP and MAC address.
* **Layers.** The MAC address is the hardware address and only exists within the local network. A player who comes through a router shows "not on local subnet", because the host never learns their MAC.
* **Small updates.** The server sends 20 small "tick" messages a second, containing only the cells that changed (about 4 KB/s), not the whole picture. Inputs are tiny, around 35 bytes each.
* **Client and server.** Hosting starts two programs: the game you see, and a separate server process (try `ps aux | grep lightcycles`). The host's game reaches its own server over the network, through `127.0.0.1`, exactly the way everyone else's does.
* **Latency.** Press a key and the turn only shows up after a round trip to the server. Compare the ping of a wired machine with one on Wi-Fi.

## Old Chromebooks / the Linux text console

On a terminal-only Debian install, players use the raw Linux console (`TERM=linux`). That console's font can't show every symbol, so the game switches to a console-safe character set automatically.

1. **Run `./lightcycles check` (or *Check terminal* in the menu's Options) on one of the machines first.** It shows the terminal size, colors, the arena that would fit, whether port 7777 is free, and three sample lines of characters. If the auto-detected line looks wrong (boxes, blanks or `?`), pick Console or ASCII under Characters in the menu's Options (`oo`), or pass `--glyphs console` or `--glyphs ascii` to `host`/`join`.
2. **Screen size.** At 1366×768 with the standard 8×16 console font, the screen is about 170×48 characters. That fits the largest arena (110×40) plus the side panel. A bigger console font gives a smaller screen. The arena auto-fits to the smallest player's screen at the start of every round, and the lobby shows each player's screen size.
3. **Speed.** Run `./lightcycles bench` (or *Bot speed test* in Options) on the host machine. It measures how long the bots take to think and says whether 4 hard bots will keep up. Hard bots also cut back their own search automatically when they run slow.
4. **Network.** Before class, check that two machines can reach each other (e.g. `ping <other-ip>`). Some school Wi-Fi networks block devices from talking to each other ("client isolation"). If so, no LAN game can work on that network.

## Options

Everything in the menu, Options included, can also be given on the command line (`./lightcycles --help`):

```
./lightcycles             # the menu
./lightcycles host [--name N] [--port 7777] [--width W] [--height H]
                    [--rounds 5] [--spectate] [--headless] [--demo easy|medium|hard]
                    [--keep-trails] [--no-pickup] [--glyphs auto|unicode|console|ascii]
./lightcycles join HOST [--name N] [--port 7777] [--spectate] [--glyphs ...]
./lightcycles check       # terminal + network check for this machine
./lightcycles bench       # how fast this machine runs the bots
```

* The arena auto-fits to the smallest player's screen (30×14 up to 110×40), leaving room for the info panel when possible. `--width` and `--height` force a size instead.
* `--headless` runs a dedicated server with no UI. The first player who joins becomes the lobby host.
* `--demo hard` runs a headless server that loops bot-only matches forever. Watch with `./lightcycles join <ip> --spectate`.

## Network notes

The game uses TCP port 7777 (change it with `--port`). If others can't connect, open the port on the host's firewall, for example `sudo ufw allow 7777/tcp`.

## What's in the folder

```
lightcycles        the script you run: it starts the game in src/
src/
  __main__.py      reads the command line, or opens the menu when there is none
  menu.py          the launcher menu
  client.py        what each player sees: lobby, arena, info panel; sends key presses
  server.py        runs the match for everyone: lobby, rounds, ticks, bots
  game.py          the rules: movement, crashes, boost, pickups (no networking)
  bots.py          how the bots steer
  names.py         the list of rider names from the Iliad
  protocol.py      the JSON messages sent over the network
  glyphs.py        the character sets for different terminals
  tools.py         the check and bench commands
tests/             automated tests (see below)
docs/              the screenshot in this README
```

## Tests

```
python3 -m unittest discover tests
```

## License

MIT, see [LICENSE](LICENSE).
