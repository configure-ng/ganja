# Ganja

**Genuinely Awesome Neural Joysound Alternative**

![Ganja's mascot, a sleepy leaf, singing karaoke on a stage](images/banner.jpg)

Ganja turns a computer or Raspberry Pi into a karaoke box: songs play full screen on the TV, and everyone picks and queues them from their phone by scanning a QR code. It finds songs on YouTube, and its optional AI add-on makes karaoke tracks out of ordinary music videos.

- 🎤 **Karaoke from any song**: a neural network takes the singer out, and the words light up on the TV as they are sung.
- 🎼 **Notes to sing along to**: the melody scrolls past as bars, with each mic's pitch drawn live on top.
- 🎯 **Real singing scores**: pitch, stability, long notes, vibrato and expression, with the record to beat on every song.
- 🎚️ **Key, tempo and guide vocals**: with a suggested key for each singer's range.
- 🈂️ **Lyrics for videos without them**: with furigana, romaji or kana for Japanese songs.
- 📦 **One file per song**: video, music, vocals, lyrics and notes in one MP4 that also plays anywhere else.
- 📝 **Add many songs at once**: paste or upload a list, check the matches, and see how far each song is and how long it has left.
- 🎁 **Share songs**: export one song or the whole library, ready to sing in someone else's Ganja.
- 📱 **Made for phones**: search, queue, control playback and send cheers to the TV, with no app to install.
- 📊 **Every night kept**: play history, rankings and top scores, by session or for all time.
- 🐧 **Runs on most things**: Raspberry Pi, Linux, macOS and Windows. Only the AI features want a graphics card.

Ganja is a modified version of [PiKaraoke](https://github.com/vicwomg/pikaraoke) by Vic Wong, changed since 2026 and shared under the same [GNU GPL v3](LICENSE). If you enjoy it, [buy Vic a coffee](https://www.buymeacoffee.com/vicwomg).

## Screenshots

| Waiting for a singer | Singing | The score |
| --- | --- | --- |
| ![The waiting screen](images/tv-waiting.jpg) | ![Lyrics and the note guide on the TV](images/tv-singing.jpg) | ![The score screen](images/tv-score.jpg) |

<p>
<img width="250" alt="Now playing" src="images/phone-now-playing.png">
<img width="250" alt="Queue" src="images/phone-queue.png">
<img width="250" alt="Songs" src="images/phone-songs.png">
<img width="250" alt="Play history" src="images/phone-history.png">
<img width="250" alt="Top scores" src="images/phone-scores.png">
<img width="250" alt="Add many songs" src="images/phone-import.png">
</p>

## Table of Contents

- [Supported Devices / OS / Platforms](#supported-devices--os--platforms)
- [Download](#download)
- [Quick Install](#quick-install)
- [Manual Installation](#manual-installation-advanced-users)
- [Usage](#usage)
- [Coming from PiKaraoke](#coming-from-pikaraoke)
- [Microphones](#microphones)
- [Key, tempo and guide vocals](#key-tempo-and-guide-vocals)
- [Lyrics](#lyrics-for-videos-without-them)
- [Note guide](#note-guide-and-note-charts)
- [Karaoke tracks](#karaoke-tracks-from-ordinary-songs)
- [A song server](#a-song-server-for-a-small-computer)
- [Adding many songs](#adding-many-songs-at-once)
- [Sharing songs](#sharing-songs)
- [Docker](#docker-instructions)
- [Contributing](#contributing)
- [Troubleshooting](#troubleshooting-and-guides)

## Supported Devices / OS / Platforms

- OSX
- Windows
- Linux
- Raspberry Pi 4 or higher (Pi3 works ok with overclocking)

## Download

The [latest release](https://github.com/configure-ng/ganja/releases/latest) has a package for Windows and one for Omarchy. Both download ffmpeg and the libraries they need while installing or on the first start, and offer the [AI add-on](#karaoke-tracks-from-ordinary-songs) as a choice.

- **Windows 10 and 11**: download and run [Ganja-setup.exe](https://github.com/configure-ng/ganja/releases/latest/download/Ganja-setup.exe). The installer is not signed, so Windows may warn that it does not know the app: choose **More info**, then **Run anyway**.

- **Omarchy**, and other Arch-based distributions: run this, then start **Ganja** from the app launcher.

  ```sh
  curl -fLO https://github.com/configure-ng/ganja/releases/latest/download/ganja.pkg.tar.zst && sudo pacman -U ganja.pkg.tar.zst
  ```

To upgrade, install the new release the same way. To add or remove the AI add-on later, run the Windows installer again with the add-on ticked, or **Ganja Setup** from the Omarchy app launcher. Removing Ganja (Windows Settings, or `sudo pacman -R ganja`) keeps your songs and settings.

## Quick Install

These scripts install the newest code instead of a release, and also cover macOS and other Linux distributions. For a streamlined installation that handles all dependencies (uv, ffmpeg, deno) and installs Ganja, run the following in your terminal:

### Linux & macOS

```sh
curl -fsSL https://raw.githubusercontent.com/configure-ng/ganja/master/build_scripts/install/install.sh | bash
```

### Windows (PowerShell)

```powershell
irm https://raw.githubusercontent.com/configure-ng/ganja/master/build_scripts/install/install.ps1 | iex
```

To uninstall, swap `install.ps1` for `uninstall.ps1`.

After installation, you can launch ganja from the command line with `ganja` or from a desktop shortcut. Re-running the above command will update a previous ganja installation to the latest version.

Uninstalling removes the ganja package and its shortcuts. Your songs, settings, ffmpeg, deno and uv are left in place.

## Manual installation (advanced users)

### Prerequisites

- A modern web browser (Chrome/Chromium/Edge recommended)
- Python 3.10 to 3.14: [Python downloads](https://www.python.org/downloads/)
- FFmpeg (preferably a build with lib-rubberband for transposing): [FFmpeg downloads](https://ffmpeg.org/download.html)
- A js runtime installed to your PATH. [Node.js](https://nodejs.org/en/download/) is most common, [Deno](https://deno.com/) is probably easiest for non-developers.

### Install the ganja package

We recommend installing ganja via [uv](https://github.com/astral-sh/uv), straight from this repository:

```sh
uv tool install --python 3.13 "ganja @ https://github.com/configure-ng/ganja/archive/refs/heads/master.zip"
```

Ganja is not on PyPI. The package called `ganja` there is somebody else's, so do not run `pip install ganja`.

## Usage

Run ganja from the command line with:

```sh
ganja
```

Launches the player in "headed" mode via your default browser. Scan the QR code to connect mobile remotes. Use `ganja --headless` to run as a background server for external browsers.

See the help command `ganja --help` for available options.

To upgrade to the latest version of ganja, run:

```sh
uv tool install --python 3.13 --reinstall "ganja @ https://github.com/configure-ng/ganja/archive/refs/heads/master.zip"
```

## Coming from PiKaraoke

Ganja keeps its settings, play history and AI models in `~/.ganja` (`%APPDATA%\ganja` on Windows) and its songs in `~/ganja-songs`. To bring yours along, before starting Ganja for the first time:

```sh
cp -r ~/.pikaraoke ~/.ganja
mv ~/.ganja/pikaraoke.db ~/.ganja/ganja.db
```

Then start it with `ganja -d ~/pikaraoke-songs` to go on using the same song folder. Close PiKaraoke before copying, so that its history is complete.

## Microphones

On Windows and Linux, plug in a USB microphone (such as a Rock Band / SingStar style game mic) and singers hear themselves through the speakers, with no extra software. USB mics switch on automatically the first time they are detected, including ones plugged in while Ganja is running. Built-in laptop mics, webcams and headsets stay off so they cannot feed back.

- Adjust each mic's volume (up to 200% for quiet mics) from the audio settings icon on the home screen, or under Settings > Playback. On Linux this changes only what Ganja plays, not the mic level other apps record.
- Switch any mic on or off, and tune latency, under Settings > Playback. Your choices are remembered.
- Turn the feature off entirely with `ganja --no-enable-mic-passthrough`.

### Singing scores

After each song, every mic that was sung into gets a real score from 0 to 100, and a duet also shows the two singers' combined score. Karaoke tracks carry no melody to compare against, so Ganja listens to the song's music instead: it scores how well each note sung fits the notes the music is playing at that moment, and how much of the song was sung. Singing in tune and all the way through scores high; mumbling, singing off-key or not singing scores low. A mic left near the speakers does not score from what it overhears.

The scoring cannot tell the melody from a harmony line that fits the music, so it rewards singing in tune rather than knowing the tune note for note. With no mic on, no score screen is shown. Turn scores off under Settings > Scoring.

The score screen also shows how the song was sung: pitch, stability (how steadily notes are held), long notes (how fully they are sustained; for songs with a note chart), vibrato and expression (soft against loud), each from 0 to 100, with the vibratos and scoops counted and the lowest and highest note sung. Stability, vibrato and expression can add up to 6 points for a singer who is in tune.

For a song with a note chart the TV fills in more. As you sing, a figure over the note guide says how well you hit the notes of this part of the song, with a block for each part before it. The score screen then shows the whole song: every note coloured by how well it was hit, the line you sang over them, a match for each part, and advice on what to work on.

While the score is up, and until the next song someone sings is over, the home page offers to **save your recording**: the music with the voices, mixed into one file. Anyone in the room can save it, and play or download it from **Play History**. What is not saved is thrown away, and deleting the entry from the history deletes its recording.

Scores are kept: the score screen tells you the record to beat on the song, **Play History** shows each performance's score (its menu has the breakdown and the recording, if one was saved), and **Rankings** lists the top scores, for one session or for all time.

Linux needs `pactl`, which works with both PulseAudio and PipeWire. The installer adds it (`pulseaudio-utils` on Debian/Ubuntu/Raspberry Pi OS, `libpulse` on Arch). On macOS, mic passthrough is opt-in: run `ganja --enable-mic-passthrough`.

## Key, tempo and guide vocals

The audio settings under the playback controls on the home page change how the song playing now sounds:

- **Change key** shifts it by up to an octave, at once as the song plays. (With Safari on the TV, or a TV on another computer than Ganja without HTTPS, the song starts over.) For a song with a note chart you also see the lowest and highest notes of its melody in that key, and once a singer has been scored, the key that suits the notes they have sung before. The key is remembered per singer and song.
- **Tempo** plays it at 70% to 130% speed without changing its key or starting over. Lyrics, notes and scores keep up. The next song is back at its own tempo.
- **Guide vocals**, for songs made karaoke tracks, brings the original singer back quietly or loudly to sing along to, at once as the song plays (with Safari on the TV, the song starts over). The choice stays for the songs after it.
- **Guide melody**, for songs with a note chart, plays the tune to sing along with the song, as loud as you set it. It is off until you turn it up.
- **Echo** is added to the singers' voices, and only what you hear: scores are judged without it. On macOS and Windows it is added by Ganja itself; on Linux by PipeWire, and without PipeWire there is none.

While a song plays, anyone in the room can send applause and other **cheers** to the TV from the home page.

## Lyrics for videos without them

Not every karaoke video shows the words. For those, Ganja can put lyrics on the TV. When a song is downloaded, and for every song already in the library when Ganja starts, it looks up the song's timed lyrics on [LRCLIB](https://lrclib.net), an open lyrics database. The lyrics' timing follows the original recording, which rarely starts where a karaoke video does, so Ganja also fetches the original's audio from YouTube and lines the two up by their music.

Lyrics stay off until someone turns them on. While a song plays, the **Lyrics** buttons on the home page set how they show, and anyone in the room can use them. Ganja remembers the choice for that song.

- **Off / On** for most songs.
- **Off / On / Romaji / Kana** for Japanese songs. Romaji spells the words in the Latin alphabet; kana spells every kanji out in hiragana.
- **Earlier / Later** nudges the timing half a second at a time, if the lines run ahead of or behind the music.

Japanese readings come from a dictionary and are right for most lyrics, but a poetic reading a lyricist chose on purpose can come out as the word's usual one. Songs LRCLIB does not have get no lyrics. Lyrics show two lines at a time, with furigana over kanji, and each line fills in as it is sung: word by word for songs made karaoke (below), by the note chart if there is one, and otherwise at a pace guessed from the line's length.

## Note guide and note charts

While a song plays, the TV can draw a note guide across the top of the screen: each mic's pitch as a line, moving as it is sung. Anyone can turn it on or off with the **Notes** buttons on the home page.

With the **AI add-on**, the guide also shows the song's melody as bars, one a syllable, standing still while a "now" line sweeps over them from left to right. At the right edge the guide turns to the next few seconds and the line starts again at the left. What each mic sang stays on the page until it turns, with stars where it hit the notes. A song made a karaoke track (below) gets its chart from its own vocals. Karaoke videos carry no melody, so the add-on makes one from the song's original recording: it separates the singer's voice out of the music with a neural network, tracks its pitch, and turns that into notes: each starts with its syllable and is drawn at the pitch the singer settles on, in the recording's own tuning. It uses the same original recording the lyrics are lined up against, or finds one on YouTube by name and checks it against the video. As on karaoke machines, only the lead has notes: backing vocals, which the lyrics put in parentheses, are left out, even where they sing over it, and where many sing and nobody leads the guide shows **Free section**, which is not scored. Songs with a chart are scored by the notes hit (an octave up or down counts); songs without one are scored as before.

- Charts are made in the background, one song at a time, as soon as a song is downloaded, and for the rest of the library when Ganja starts. Songs in the singing queue are done first, so a chart is usually ready before the song is sung. Charts are made again by themselves when a new version makes better ones; the songs stay playable meanwhile. A chart that failed (YouTube refusing a download, say) is tried once more each time Ganja starts.
- A chart takes one to two minutes on a modern graphics card and many more on the CPU. AMD cards compile their kernels the first time, which takes several minutes once.
- **Earlier / Later** moves the lyrics and the note bars together.
- Charts are made by machine, so expect most notes to be right, not all: backing vocals, harmonies and very fast passages can confuse them.

### Duets

In a duet, each singer has a colour for their words and notes: blue for the lower voice, pink for the higher, green where both sing. Before the first line the TV shows a tag in each colour with the name of its singer, and a small tag comes up over the words wherever the singer changes. For a song queued for two people ("Ana & Ben") the tags have their names instead.

With two mics on, the tags also say which mic takes which part: mic 1 the first, mic 2 the second. Sing into a mic before the first line and its tag lights up. To take each other's part, press **Swap** on the home page while the song plays: the tags and the colours of the mics' pitch lines change over, and stay so until another song plays. Each singer gets their own score and breakdown on the score screen, under the same name and colour: their own lines and the shared ones count, the other singer's do not. A mic that clearly sang the other part (or the whole song) better is scored on that instead, so taking the wrong part costs nothing.

Who sings what comes from the lyrics, for songs made karaoke tracks (below): some duets on LRCLIB, mostly Asian ones, name the singers, and Genius often does, if you pick its lyrics on the **Processing** page. A duet whose lyrics name nobody, or a song for three or more singers, shows in one colour. Japanese songs made before this get their singers by themselves when Ganja starts; make others again with the button beside them on the **Processing** page, or **Reprocess** in their menu under **Songs**.

## Karaoke tracks from ordinary songs

With the AI add-on, an ordinary music video becomes a karaoke track by itself. When a song is downloaded (and for the rest of the library when Ganja starts), its lead vocals are separated from the music with a neural network. The song then plays with the music alone, and its lyrics are timed to the separated vocals word by word, so the line on the TV fills in as each word is sung. Its note chart is made from the same vocals.

- Lyrics come from the video's YouTube captions when they match the song, else from LRCLIB; with neither, the vocals are written down by speech recognition ([Whisper](https://github.com/openai/whisper)). Whisper force-aligns the lyrics to the vocals and also transcribes them, and each line is placed from whichever of the two placed it best; stretches still in doubt are aligned again on their own, and vocals drowned in reverb are de-reverbed and tried again.
- A song that is already a karaoke track (no lead vocals, or "karaoke" or "off vocal" in its title) is left as it is, and gets lyrics and a chart from its original recording as above.
- Before a song counts as done, its lyrics are checked against the singing. Lyrics whose words are not the ones heard belong to another song: Ganja looks for others on LRCLIB that match what it hears, and uses the video's captions or writes down what it hears if there are none. Lyrics you picked yourself are kept, whatever their words. Lyrics that cover less than half of it are not used: Ganja shows them at their published times if those fit, or else writes down what it hears. If that is not enough either, the song is marked **Failed**, the **Processing** page says why and what to do, and it plays with its own video and sound until it is made again.
- **Guide vocals volume** in Settings mixes some of the singer back in, for those who want a guide.
- The **Processing** page (in the menu, for the host) shows the song being processed and each step, the songs waiting, those done lately, and the add-on's log. A song whose lyrics came out wrong can be processed again with lyrics from another source: the captions, LRCLIB, speech recognition, or a song picked on [Genius](https://genius.com) (with a Genius API token set in Settings). The separated vocals are kept, so this only redoes the lyrics and the chart.
- A song takes two to three minutes on a modern graphics card, the note chart coming last. The result is one karaoke file (below), about 10 MB larger than the video was.

### One file per song

Once a song is processed, its MP4 in the song folder holds everything: the original audio and video, the music without the singer, the singer alone, the lyrics timed by word, and the note chart. Copy that file into the song folder of another Ganja and it plays there with all of it, without processing and without the AI add-on, so a computer with a graphics card can make songs for a Raspberry Pi.

It is an open format: a [Stems](https://www.native-instruments.com/en/specials/stems/) MP4, made for DJ software, with the [karaoke tags of Loukai](https://github.com/monteslu/loukai/blob/main/docs/m4a_format.md), an open source karaoke player. Any video player plays it as the original song. Loukai's own `.stem.mp4` files work in Ganja too. Furigana and the exact notes are kept in a tag of Ganja's own, `com.ganja:song` (JSON), which other programs pass over.

Only songs that are `.mp4` files, as downloads are, become one file. Others keep their karaoke track in Ganja's data folder.

The add-on is optional because it is large: the models are a 5.2 GB download, and PyTorch another 0.5-3 GB, or 7 GB for an AMD card on Linux. The installers ask whether to add it (or pass `--ai` to `install.sh`, `-AI` to `install.ps1`), and pick the PyTorch build for the graphics card: CUDA for NVIDIA, ROCm for AMD, otherwise the CPU. They end with downloading the models. That can be skipped, as Ganja downloads what is missing with the first song; `ganja download-models` does it at any other time. On Windows, AMD cards need Windows 11, AMD Software: Adrenalin Edition 26.11.2 or newer, and a card that [AMD's PyTorch for Windows covers](https://rocm.docs.amd.com/projects/ai-ecosystem/en/latest/compatibility/compatibility-matrix.html): most desktop Radeon RX 7000 and 9000 cards. This is new and has not been tried on a real Radeon under Windows yet.

The lyric timing is ported from [kagebarton's PiKaraoke fork](https://github.com/kagebarton/pikaraoke). The lead singer is told from the backing vocals by [becruily's karaoke model](https://huggingface.co/becruily/mel-band-roformer-karaoke), which is downloaded with the first note chart and may not be used commercially.

## A song server for a small computer

A small PC or Raspberry Pi can run everything guests see (the TV, the phones, the queue, the mics and the scores) while another Ganja on your network, on a computer with a graphics card, makes the songs. The small one then needs no AI add-on. A computer that does both needs none of this.

1. On the computer with the graphics card, install Ganja with the AI add-on (or use the [NVIDIA Docker image](#docker-instructions)). Under **Settings > Karaoke tracks and note charts**, turn on **Make songs for another Ganja**. It downloads the models if they are missing, and shows a key.
2. On the small computer, install Ganja without the add-on. In the same place in its settings, enter the other computer's address as **Song server** (`192.168.0.5`, or `192.168.0.5:5556` if its port is not 5555) and the **Song server key**. It says at once whether it is connected.

- The songs, the lyrics and the play history stay on the small computer. Only sound goes over, about 200 MB for a four-minute song, so connect it by cable if you can.
- If the song server is off or restarting, songs wait on the **Processing** page and go on once it is back, losing only the step they were at. A song whose turn comes meanwhile plays with its own video and sound.
- Run the same version of Ganja on both. The settings say so if one has to be updated.
- The connection is not encrypted: use it at home, not over the internet.

## Adding many songs at once

**Add many songs**, a link on the **Add New** page for the host, takes a list: a song on each line, or an uploaded text or JSON file. Each song is looked up on YouTube, and nothing is downloaded until you have seen the matches and pressed the button.

- With the AI add-on, songs are made karaoke from their original recordings. The video nearest the song's usual length is chosen, going by the lengths LRCLIB lists, and then the LRCLIB lyrics nearest that video's length. The video's own captions are still used instead when they agree with those lyrics. A song LRCLIB does not have gets its lyrics from Genius (with a Genius API token set in Settings), else its captions or speech recognition.
- Pick another video from a song's list, or press **Change** for other lyrics. Songs tagged **Check** have no lyrics, lyrics from Genius, or lyrics whose length does not match the video.
- Without the add-on, or with **Make karaoke** off, karaoke videos are downloaded as they are.

The page explains both formats, with sample files to download. A JSON file is a list of titles or objects. Only `title` or `url` is needed:

```json
[
  "Queen - Bohemian Rhapsody",
  { "artist": "a-ha", "title": "Take On Me" },
  { "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "lyrics": "captions" },
  { "artist": "ABBA", "title": "Dancing Queen", "karaoke": false }
]
```

`lyrics` can be `captions` or `transcribe` (speech recognition); `lrclib_id` or `genius_id` names the exact lyrics.

## Sharing songs

The host can hand songs to someone else, and add songs someone else exported.

- **One song**: choose **Export** in its menu on the **Songs** page. A karaoke song downloads as its one file, with its lyrics, notes and vocals. A song of several files (an MP3 with its CDG, a video with subtitles) downloads as a ZIP.
- **The whole library**: press **Share** on the **Songs** page, then **Export the whole library**. It downloads as one ZIP, folders included.
- **Adding them**: the other person opens the same **Share** page in their Ganja and chooses the files. Karaoke songs are ready to sing at once, without the AI add-on. Songs they already have are left alone.

Songs still being processed are exported without their karaoke track, so wait for the **Processing** page to finish. A song made karaoke from a file other than an `.mp4` is always exported without it. Play history, scores and favourites are not exported.

For a very large library, unpacking the ZIP into the other song folder and pressing **Sync Now** in Settings does the same as uploading it.

## Docker instructions

Each release has two images: `ghcr.io/configure-ng/ganja:latest`, for PCs and Raspberry Pi, and `ghcr.io/configure-ng/ganja:nvidia`, which includes the [AI add-on](#karaoke-tracks-from-ordinary-songs) for PCs with an NVIDIA card. Note the requirements for port mapping, LAN IP specification, and persistent volume mounts (set to ~/.ganja in the example for simplicity):

```sh
docker run -d --name ganja --restart unless-stopped -p 5555:5555 \
  -e TZ=Europe/London \
  -v ~/ganja-songs:/app/ganja-songs \
  -v ~/.ganja:/home/ganja/.ganja \
  ghcr.io/configure-ng/ganja:latest \
  -u http://<YOUR_LAN_IP>:5555
```

For the NVIDIA image, change `latest` to `nvidia` and add `--gpus all`. It takes about 6 GB, plus 6 GB of models downloaded with the first song, and needs NVIDIA driver 580 or newer, the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) and a card with at least 6 GB of memory. On Linux, `--network host` in place of `-p` lets Ganja find its own address, so `-u` can be left out.

Files are written as user 1000 and group 1000; set `PUID` and `PGID` to change that. To build an image from a checkout instead: `docker build -f build_scripts/docker/Dockerfile -t ganja .`, with `--build-arg EXTRA=cuda` for the NVIDIA one.

### Unraid

1. Install **Nvidia Driver** from the Apps tab, with driver 580 or newer, and restart Docker or the server when it asks.

2. Open Unraid's terminal (the **>\_** icon) and run this, which adds Ganja to the list of templates:

   ```sh
   curl -fL --create-dirs -o /boot/config/plugins/dockerMan/templates-user/my-Ganja.xml https://raw.githubusercontent.com/configure-ng/ganja/master/build_scripts/docker/unraid.xml
   ```

3. On the **Docker** tab, choose **Add Container**, pick **Ganja** under **Template**, check the two folders and press **Apply**.

4. Open `http://<UNRAID_IP>:5555`, and put `http://<UNRAID_IP>:5555/splash` on the TV from any computer's browser. The first song waits for the models to download.

To have it make songs for a smaller computer at the TV instead, see [A song server](#a-song-server-for-a-small-computer).

Without an NVIDIA card, change the repository to `ghcr.io/configure-ng/ganja:latest` and empty **Extra Parameters** (in the advanced view): songs play, but karaoke tracks are not made.

### Settings

Set `TZ` to your own timezone, taken from the "TZ identifier" column of the [tz database list](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones).

A configurable docker-compose example is in [build_scripts/docker](../build_scripts/docker/docker-compose.yml.example).

To run under a path prefix (e.g., `/karaoke`), add `--base-path /your-path` and set `-u` to the public origin. Example: `--base-path /karaoke -u https://example.com`. Ganja will generate links under `/karaoke` automatically. For reverse proxy setups, the proxy must forward both HTTP and WebSocket traffic for that path to Ganja. Path-based nginx-proxy setups typically also need `VIRTUAL_PATH=/karaoke` with `VIRTUAL_DEST=/`.

## Contributing

Contributions are welcome. See the [development guide](development.md) for setup, tests and the PR conventions.

## Troubleshooting and guides

Much of the PiKaraoke wiki applies to Ganja too. See its [Troubleshooting page](https://github.com/vicwomg/pikaraoke/wiki/Troubleshooting) for help with issues.

There are also some great guides [on the wiki](https://github.com/vicwomg/pikaraoke/wiki/) to running PiKaraoke in all manner of bizarre places including Android, Chromecast, and embedded TVs!
