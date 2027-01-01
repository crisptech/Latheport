# Sound editor

Open it with ☰ → *Sound editor…*, *Open editors* in the notification area's menu, *Tools* → *Edit the sound…* in the player's right-click menu, or `Latheport.exe --sound song.mp3`. To mix several sounds, use [Multitrack](#multitrack).

It opens any file Latheport plays and shows it as a waveform. The file you opened is never written over. An hour of WAV shows in under a second and an hour of MP3 in about two.

## Moving and selecting

| Key or mouse | What it does |
|---|---|
| Space | Play from the cursor, or just the selection; again to stop |
| Home, End | Go to the start or the end |
| Drag, Shift+click | Select, extend the selection |
| Ctrl+wheel, + and − | Zoom, down to single samples |
| 0 | Show the whole sound |
| Delete | Take the selection out |
| Ctrl+Z, Ctrl+Y | Undo, redo |
| S | *Spectrum* |
| L | *Levels* |
| F | *Frequencies…* of the selection |

On the ruler, the left button drags the time and the right button selects.

*Edit ▾* (or the right mouse button) cuts, copies, pastes, heals or silences the selection, or keeps only that. It also changes the sample rate and the channels.

## Effects

*Effects* changes the selection, or all of the sound:

- fade in or out, 3 dB louder or quieter
- normalise to a peak of -1 dB
- loudness to -14 LUFS (streaming) or -23 LUFS (EBU R 128)

*Speed and pitch…* plays it at 25 to 400 % of its speed, up to 12 semitones higher or lower, or both together as on a tape. *Listen* lets you hear it first. It tells a single voice from music by itself, or you choose under *Kind of sound*.

## Repairs

- **Steady noise:** select a moment with nothing else in it, choose *Effects* → *Learn the noise*, then *Reduce the noise*.
- **One noise** (a cough, a chair): open *Spectrum* (S), draw a box around it, and make it quieter or *Heal* it (H).
- *Take out clicks* (vinyl crackle, digital ticks), *Rebuild clipped peaks* and *Take out mains hum*. Clicks longer than 2 ms, light clipping and hum whose pitch drifts are left as they are.
- *Less room echo* takes down what a room leaves ringing. *Much less room echo* is meant for speech, as it also quietens held notes.

## Rack

*Rack* holds effects you hear while the sound plays: an equaliser, a compressor and a limiter. *Add effect ▾* puts in a graphic equaliser, a noise gate, a de-esser, a delay, a reverb or stereo tools. Right-click one to move it or take it out.

- *Save as…* writes what you hear. The waveform shows the sound before the rack until *Apply rack* makes it part of the sound.
- *Presets ▾* keeps a rack by name. Those, and five that come with Latheport, can be put over many files as *Effects* in [Convert's options](converting.md#options-and-presets).

## Levels

*Levels* (L) meters what plays and measures loudness, loudness range and true peak as EBU R 128 says. It also draws the two sides against each other: upright means the same on both, flat means they cancel out in mono.

## Saving

*Save as…* writes a new file: WAV (16, 24 or 32 bits), FLAC (16 or 24), MP3, M4A, Opus or Ogg. Saving with no edits gives back the sound bit for bit in the formats that can hold it.

## Multitrack

☰ → *Multitrack…* mixes several sounds.

- **Add** files with *Add…* or by dropping them, at any sample rate.
- **Parts:** drag one to move it, its ends to trim it, its top corners to fade it. Where two overlap they crossfade. *Split* (S) cuts at the cursor. Right-click for louder, quieter, speed and pitch. Hold Alt to stop parts sticking to each other.
- **Tracks** have volume, pan, *M* (mute) and *S* (solo). *…* beside them opens the track's rack or sends it through a bus.
- *Curves ▾* draws a track's volume (V) or pan (P) over time: click to add a point, drag to move it, right-click to take it out.
- **Record** (R) records the microphone onto the selected track while the rest plays. To record over just one stretch, choose it first by dragging along the ruler with the right button.
- *File ▾* saves the session (`.lpmix`), which names your sound files and never changes them. Recordings go into a folder beside it.
- *Mix down…* writes the mix as a 24-bit WAV file.
