# Uninstalling

Any of these opens the uninstall window:

- ☰ → *Settings* → *Uninstall Latheport...*
- Windows' **Settings → Apps → Installed apps**, where Latheport adds itself the first time you open it
- `latheport-cli uninstall` in a terminal, which asks there instead

The window lists what goes, each line with its size. You can keep your settings and presets, your engines and smart tools, or your colour history. When it's done, every item is looked for again, and the window says *Everything was removed* or exactly what couldn't be and why.

| What goes | What stays |
|---|---|
| settings, presets, colour history, recent files, player positions, watched folders | what you made: conversions, screenshots, recordings, playlists |
| drafts of unsaved Markdown changes | any file of yours in one of Latheport's folders (the folder stays too) |
| downloaded engines and smart tools | folders the updater didn't make |
| the right-click menu, Default apps, Start with Windows, the Start menu shortcut, the Installed apps entry | other programs' entries in the keys Windows shares |
| what updates left, temporary files and the program itself | |

Programs Latheport installed for you with winget (FFmpeg, and LibreOffice from before 2.0) are listed with a tick box each, off by default, since other programs may use them.

## In a terminal

```
latheport-cli uninstall --dry-run                 # what would go, each with its size; removes nothing
latheport-cli uninstall --keep-engines --yes      # everything but the engines and smart tools, without asking
```

Options: `--keep-settings`, `--keep-engines`, `--keep-colours`, `--dry-run` and `--yes`.

The full list of what Latheport writes, where, and which part of it writes each, is [`latheport/footprint.py`](../latheport/footprint.py).
