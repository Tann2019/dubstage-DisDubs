# -*- coding: utf-8 -*-
"""
DubForge - Dub-Packs aus Videos bauen.
DubForge - build dub packs from video.

Ablauf / flow:
  Quelle -> Analysieren -> Clips auf Spuren verteilen -> Pack bauen.
  Source -> Analyse -> Arrange clips on tracks -> Build pack.

Spuren / tracks:
  Jede Spur ist ein Sprecher. Der Spurname landet im Dateinamen des Clips
  (03_Snake_5-460.wav) - genau daraus liest DisDubs die Rollen, DubStage
  liest ihn als Beschriftung. Das Pack-Format bleibt unveraendert.
  Each track is a speaker. The track name goes into the clip file name
  (03_Snake_5-460.wav) - which is exactly what DisDubs casts parts from,
  and what DubStage shows as the label. The pack format is unchanged.
"""

import os
import sys
import json
import time
import queue
import shutil
import threading
import traceback
import tempfile
import re
import subprocess

import atexit
import webbrowser
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dubforge_core as pc
import updater as upd
import appwin
import transcription as asr

APP_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(APP_DIR, "packs")
CFG_PATH = os.path.join(APP_DIR, "dubforge_settings.json")
LOG_PATH = os.path.join(APP_DIR, "dubforge.log")     # letzte Sitzung / last session
HELP_URL = "https://github.com/Tann2019/dubstage-DisDubs#readme"

# ---- Farben / colours ------------------------------------------------------
# Der Schneideraum von DisDubs: neutrale Graustufen, Hoehe durch hellere
# Flaeche statt Schatten. Bernstein (Kodak-Randnummer) fuer alles, was man
# anklicken kann; Rot nur, solange das Band laeuft. Werte wie in
# DiscordDubs/packages/client/src/styles.css, damit beide zusammengehoeren.
# DisDubs' cutting room: neutral greys, elevation by lighter surface, amber
# for anything you can act on, red only while the tape rolls.
PAGE = "#131417"      # Fenster / window
PANEL = "#1a1c20"     # Karten je Schritt / step panels
LIFT = "#212429"      # Knoepfe / buttons
LIFT_HI = "#2b2f35"   # Knopf unter der Maus / hovered button
FIELD = "#0f1013"     # vertieft: Felder, Zeitleiste, Liste, Log / recessed
LANE_ALT = "#131417"  # jede zweite Spur / every other lane
LINE = "#2f3339"
LINE_SOFT = "#24272c"
INK = "#e4e6ea"
INK_DIM = "#aeb3bb"
INK_FAINT = "#757b85"
AMBER = "#f0b45c"     # Handlung, Auswahl, Fokus / action, selection, focus
AMBER_HI = "#f6c77f"
AMBER_DEEP = "#a97c2e"
AMBER_INK = "#1d1607"  # Schrift auf Bernstein / text on amber
REC = "#e8524a"       # nur: Wiedergabe laeuft / only: playback rolling
LEADER = "#d8d2c4"    # markierter Abschnitt / marked section
GOOD = "#6fcf8f"
WARN = "#dba94f"
WARN_BG = "#2a2417"
SEL_ROW = "#2e2a22"   # gewaehlte Listenzeile / selected list row
WAVE = "#3a3f47"      # Welle ausserhalb der Clips / wave outside clips
BAN = "#2a2417"       # Update-Banner / update banner
BAN_TXT = "#1f1b12"

# Altnamen, damit der Rest des Codes unveraendert lesbar bleibt.
# Legacy names the rest of the code still uses.
BG, BG2, BG3 = PAGE, PANEL, FIELD
FG, DIM = INK, INK_DIM
ACC, ACC2 = AMBER, LEADER

# Spurfarben - jede Spur ist ein Sprecher: Fettstift-Toene, gedaempft, damit
# sie auf Grau nicht flimmern, und keiner so nah am Bernstein, dass man ihn
# mit der Auswahl verwechselt.
# Track colours - one per speaker: muted grease-pencil hues, none close
# enough to amber to be mistaken for the selection.
# Die Zahl der Spuren ist nicht begrenzt: nach diesen Farben kommt eine
# hellere und eine tiefere Runde derselben Toene (unten, nach _blend), danach
# wiederholt sich die Reihe - die Namen in der Rinne bleiben eindeutig.
# The number of tracks is unlimited: after these come a lighter and a deeper
# round of the same hues (below, after _blend); past that the palette repeats
# and the names in the gutter keep tracks apart.
TRACK_BASE = ["#6fa8dc", "#86c99a", "#e3879a", "#ab93e6",
              "#5cc6c0", "#e8936b", "#d98ac8", "#9fb3c8"]

# Zeitleisten-Geometrie in Pixeln bei 100 %; _apply_scale rechnet sie auf
# die Bildschirmskalierung um.
# Timeline geometry in pixels at 100 %; _apply_scale converts them for the
# display scaling.
_BASE_GEOM = {"GUTTER": 136, "RULER_H": 22, "WAVE_H": 64, "LANE_H": 36,
              "ADD_H": 26, "EDGE_PX": 6}
LANE_FULL = 36        # Spurhoehe bis acht Spuren / lane height up to eight
LANE_MIN = 22         # so flach werden Spuren hoechstens / the flattest lane
GUTTER = 136          # linke Spalte mit Spurnamen / left column with track names
RULER_H = 22
WAVE_H = 64
LANE_H = 36
ADD_H = 26
EDGE_PX = 6           # Griffbreite an Cliprändern / edge grab width
PLAY_FPS = 10         # Bildrate der bewegten Vorschau / preview frame rate
PLAY_PAD = 0.5        # Anlauf und Auslauf beim Anhoeren / run-up, run-out
MIN_SCENE = 1.0       # kuerzer darf eine Szene nicht werden / floor

UI_SCALE = 1.0


def px(n):
    """Pixel bei 100 % -> Pixel auf diesem Bildschirm / 100 % px -> real px."""
    return int(round(n * UI_SCALE))


def _apply_scale(scale):
    global UI_SCALE
    UI_SCALE = max(1.0, min(3.0, float(scale)))
    for name, val in _BASE_GEOM.items():
        globals()[name] = px(val)


def _blend(a, b, f):
    """Farbe a nach b mischen, f = 0..1 / mix colour a toward b."""
    a, b = a.lstrip("#"), b.lstrip("#")
    out = []
    for i in (0, 2, 4):
        x, y = int(a[i:i + 2], 16), int(b[i:i + 2], 16)
        out.append(int(round(x + (y - x) * f)))
    return "#%02x%02x%02x" % tuple(out)


TRACK_COLORS = (TRACK_BASE + [_blend(c, INK, 0.38) for c in TRACK_BASE]
                + [_blend(c, PAGE, 0.22) for c in TRACK_BASE])
# Farben aelterer Versionen -> gleiche Stelle in der neuen Palette.
# Older versions' colours -> the same slot in the new palette.
LEGACY_COLORS = dict(zip(["#7c5cff", "#43d69a", "#ff8a5c", "#5cc8ff",
                          "#ffd166", "#ff6b9d", "#9be36a", "#c58cff"],
                         TRACK_BASE))


def track_color(i):
    """Farbe fuer die i-te Spur / colour for the i-th track."""
    return TRACK_COLORS[i % len(TRACK_COLORS)]


# Schriften: Bahnschrift ist die DIN der Klappen und Objektivringe - in
# DisDubs die Schrift der Klappe. Fehlt sie, bleibt es bei Segoe UI.
# Fonts: Bahnschrift is the DIN of slates and lens barrels - DisDubs' slate
# face. Without it everything falls back to Segoe UI.
if os.name == "nt":
    FONT, FONT_SB = "Segoe UI", "Segoe UI Semibold"
    SLATE, SLATE_COND = "Bahnschrift SemiBold", "Bahnschrift SemiBold Condensed"
    MONO = "Cascadia Mono"
else:
    FONT = FONT_SB = SLATE = SLATE_COND = "DejaVu Sans"
    MONO = "DejaVu Sans Mono"


def _settle_fonts(root):
    """Nicht vorhandene Schriften ersetzen / replace missing families."""
    global SLATE, SLATE_COND, MONO
    try:
        import tkinter.font as tkfont
        have = set(tkfont.families(root))
    except Exception:
        return
    if SLATE not in have:
        SLATE = FONT_SB
    if SLATE_COND not in have:
        SLATE_COND = SLATE
    if MONO not in have:
        MONO = "Consolas" if "Consolas" in have else "Courier New"


# ==========================================================================
#  Sprache / language
# ==========================================================================

LANG = "de"
LANG_NAMES = {"de": "Deutsch", "en": "English"}


def set_lang(code):
    global LANG
    LANG = "en" if str(code).lower().startswith("en") else "de"
    pc.set_lang(LANG)


# (deutsch, english)
T = {
    "title":        ("DubForge  -  Dub-Packs aus Videos bauen",
                     "DubForge  -  build dub packs from video"),
    "tagline":      ("Packs fuer DubStage und DisDubs",
                     "packs for DubStage and DisDubs"),
    "lang_label":   ("Sprache:", "Language:"),

    # --- Schritt 1
    "s1":           ("Quelle", "Source"),
    "src_url":      ("YouTube-Link", "YouTube link"),
    "src_file":     ("Datei auf der Platte", "File on disk"),
    "pick_file":    ("Datei waehlen ...", "Choose file ..."),
    "open_pack":    ("Pack weiterbearbeiten ...", "Reopen a pack ..."),
    "from":         ("Von:", "From:"),
    "to":           ("Bis:", "To:"),
    "time_hint":    ("z.B. 1:30 oder 0:02:15.5, leer = alles",
                     "e.g. 1:30 or 0:02:15.5, empty = everything"),
    "sep_voc":      ("Stimmen von Musik trennen (Demucs)",
                     "Separate vocals from music (Demucs)"),
    "analyze":      ("Laden und analysieren", "Load and analyse"),
    "upd_ytdlp":    ("yt-dlp aktualisieren", "Update yt-dlp"),
    "ytdlp_ver":    ("yt-dlp %s (%d Tage alt)", "yt-dlp %s (%d days old)"),
    "ytdlp_old":    ("yt-dlp ist %d Tage alt. YouTube aendert staendig etwas - "
                     "bei Download-Problemen zuerst aktualisieren.",
                     "yt-dlp is %d days old. YouTube keeps changing things - "
                     "update it first if downloads fail."),
    "st_upd":       ("Aktualisiere yt-dlp ...", "Updating yt-dlp ..."),
    "upd_done":     ("Jetzt: yt-dlp %s", "Now: yt-dlp %s"),
    "ytdlp_fail":   ("Aktualisierung hat nichts geaendert. Im Terminal:\n"
                     "\"%s\" -m pip install --upgrade yt-dlp",
                     "The update changed nothing. In a terminal:\n"
                     "\"%s\" -m pip install --upgrade yt-dlp"),
    "upd_same":     ("Die Version ist unveraendert: %s\n\n"
                     "Meist liegt eine aeltere yt-dlp.exe im PATH und hat "
                     "Vorrang vor der Installation, die pip erneuert hat. "
                     "Welche Datei benutzt wird, steht im Protokoll - diese "
                     "Datei entfernen oder direkt erneuern.",
                     "The version has not changed: %s\n\n"
                     "Usually an older yt-dlp.exe sits in PATH and takes "
                     "precedence over the installation pip just updated. "
                     "The log shows which file is in use - remove or update "
                     "that file."),
    "dl_hint":      ("Der Download ist fehlgeschlagen. yt-dlp ist %d Tage alt - "
                     "das koennte die Ursache sein, wenn oben ein Fehler beim "
                     "Auslesen der Seite steht.",
                     "The download failed. yt-dlp is %d days old - that may be "
                     "the cause if the log shows an error while reading the "
                     "page."),
    "demucs_hint":  ("Erster Lauf mit Demucs dauert laenger (Modell wird geladen).",
                     "The first Demucs run takes longer (the model is downloaded)."),

    # --- Schritt 2
    "s2":           ("Clips und Spuren", "Clips and tracks"),
    "canvas_empty": ("Noch nichts geladen  -  oben eine Quelle waehlen und "
                     "'Laden und analysieren' klicken, oder einen Pack "
                     "weiterbearbeiten.",
                     "Nothing loaded yet  -  choose a source above and click "
                     "'Load and analyse', or reopen a pack."),
    "zoom_in":      ("Zoom +", "Zoom +"),
    "zoom_out":     ("Zoom -", "Zoom -"),
    "zoom_all":     ("Alles zeigen", "Fit all"),
    "zoom_sel":     ("Auf Clip zoomen", "Zoom to clip"),
    "mouse_hint":   ("In einer Spur ziehen legt einen Clip an. Clips lassen sich "
                     "verschieben (auch in eine andere Spur), Raender ziehen "
                     "trimmt, Strg+Rad zoomt.",
                     "Drag in a track to make a clip. Drag clips to move them "
                     "(also into another track), drag an edge to trim, "
                     "Ctrl+wheel to zoom."),
    "keys_t":       ("Tastatur und Maus", "Keyboard and mouse"),
    "keys_guide":   ("Anleitung oeffnen", "Open the guide"),
    "keys_close":   ("Schliessen", "Close"),
    "add_track":    ("+ Spur", "+ Track"),
    "add_track_row": ("+ Spur hinzufuegen, eine je Sprecher",
                      "+ Add a track, one per speaker"),
    "track_default": ("Stimme", "Voice"),
    "track_new":    ("Sprecher %d", "Speaker %d"),
    "tracks_hint":  ("Spuren nach dem Sprecher benennen - DisDubs verteilt "
                     "danach die Rollen (hoechstens halb so viele Sprecher wie "
                     "Clips).",
                     "Name tracks after who speaks - DisDubs casts parts from "
                     "them (at most half as many speakers as clips)."),
    "col_nr":       ("#", "#"),
    "col_track":    ("Sprecher", "Speaker"),
    "col_start":    ("Start", "Start"),
    "col_end":      ("Ende", "End"),
    "col_len":      ("Laenge", "Length"),
    "col_caption":  ("Untertitel", "Subtitle"),
    "insp_title":   ("Clip %d von %d", "Clip %d of %d"),
    "insp_none":    ("Kein Clip gewaehlt", "No clip selected"),
    "insp_track":   ("Sprecher / Spur:", "Speaker / track:"),
    "insp_start":   ("Start:", "Start:"),
    "insp_end":     ("Ende:", "End:"),
    "caption":      ("Untertitel:", "Subtitle:"),
    "caption_hint": ("Enter speichert und springt zum naechsten Clip. Die "
                     "Leertaste spielt ab, solange nichts getippt ist; Esc "
                     "fuehrt zurueck zur Zeitleiste.",
                     "Enter saves and jumps to the next clip. Space plays the "
                     "clip while nothing is typed; Esc goes back to the "
                     "timeline."),
    "keys_hint":    ("Leertaste\tanhoeren / anhalten\n"
                     "S\tClip teilen\n"
                     "Strg+D\tClip duplizieren (in die naechste Spur)\n"
                     "Entf\tClip loeschen\n"
                     "Pfeile links/rechts\tClip verschieben\n"
                     "Pfeile hoch/runter\tSpur wechseln\n"
                     "Strg+Z / Strg+Y\trueckgaengig / wiederholen\n"
                     "Strg+Mausrad\tzoomen\n"
                     "Doppelklick\tClip anhoeren\n"
                     "Rechtsklick\tSpur und Clip bearbeiten; auf der Welle: Szene kuerzen",
                     "Space\tplay / stop\n"
                     "S\tsplit the clip\n"
                     "Ctrl+D\tduplicate the clip (into the next track)\n"
                     "Del\tdelete the clip\n"
                     "Left / right\tnudge the clip\n"
                     "Up / down\tmove it to another track\n"
                     "Ctrl+Z / Ctrl+Y\tundo / redo\n"
                     "Ctrl+wheel\tzoom\n"
                     "Double-click\tplay the clip\n"
                     "Right-click\ttrack and clip options; on the wave: trim the scene"),
    "help":         ("Hilfe", "Help"),
    "guide_btn":    ("Anleitung fuer DisDubs", "DisDubs guide"),
    "guide_t":      ("Eine Szene fuer DisDubs bauen", "Making a scene for DisDubs"),
    "guide_intro":  ("DisDubs gibt jeder Figur einer Szene eine eigene Rolle, damit "
                     "Freunde je eine uebernehmen und zusammen aufnehmen koennen. "
                     "Welche Figuren es gibt, liest DisDubs aus den Namen deiner "
                     "Spuren. So geht's:",
                     "DisDubs gives every character in a scene their own part, so "
                     "friends can each take one and record together. It works out "
                     "the characters from your track names. Here's how:"),
    "guide_1t":     ("Szene laden", "Load the scene"),
    "guide_1":      ("In Schritt 1 einen YouTube-Link einfuegen oder eine Videodatei "
                     "waehlen.\n"
                     "• Mit Von / Bis nur die Szene ausschneiden. DisDubs nimmt auf "
                     "freien Servern Szenen bis 3:00 an (mit Studio bis 10:00, mit "
                     "Studio Pro bis 20:00).\n"
                     "• \"Stimmen von Musik trennen\" angehakt lassen. Das ergibt die "
                     "Musik ohne Stimmen, ueber die alle aufnehmen. Ohne sie laeuft "
                     "in DisDubs keine Musik unter der Aufnahme.\n"
                     "• \"Laden und analysieren\" klicken. Alles laeuft auf deinem PC; "
                     "beim ersten Mal wird das Trennmodell geladen, das dauert "
                     "laenger.",
                     "Paste a YouTube link or pick a video file in step 1.\n"
                     "• Use From / To to cut out just the scene. DisDubs takes scenes "
                     "up to 3:00 on free servers (10:00 with Studio, 20:00 with "
                     "Studio Pro).\n"
                     "• Leave \"Separate vocals from music\" ticked. That makes the "
                     "music-only track everyone records over. Without it there is "
                     "no music under the recording in DisDubs.\n"
                     "• Click \"Load and analyse\". Everything runs on your PC; the "
                     "first run downloads the separation model, so it takes longer."),
    "guide_2t":     ("Eine Spur je Figur", "One track per character"),
    "guide_2":      ("DubForge zerlegt den Dialog in Clips. Jetzt festlegen, wer "
                     "welchen spricht.\n"
                     "• Fuer jede Figur einmal \"+ Spur\" klicken und dann links "
                     "doppelt auf den Spurnamen klicken, um ihn umzubenennen, z.B. "
                     "\"Snake\" und \"Otacon\".\n"
                     "• Jeden Clip in die Spur der Figur ziehen, die ihn spricht - "
                     "oder den Clip waehlen und Pfeil hoch / runter druecken.\n"
                     "• Mit der Leertaste oder einem Doppelklick anhoeren, wer "
                     "spricht.",
                     "DubForge splits the dialogue into clips. Now say who speaks "
                     "each one.\n"
                     "• Click \"+ Track\" once per character, then double-click a "
                     "track's name on the left to rename it, e.g. \"Snake\" and "
                     "\"Otacon\".\n"
                     "• Drag each clip into the track of the character who says it, "
                     "or select it and press Up / Down.\n"
                     "• Press Space or double-click a clip to hear who's speaking."),
    "guide_3t":     ("Namensregeln, auf die es ankommt", "Naming rules that matter"),
    "guide_3":      ("Nur wenn die Namen diese Regeln einhalten, teilt DisDubs die "
                     "Szene in Rollen auf. Sonst wird die ganze Szene EINE Rolle "
                     "fuer eine Person.\n"
                     "• Jede Spur anders nennen. Zwei Spuren mit demselben Namen "
                     "(auch nur anders gross geschrieben) zaehlen als eine Figur.\n"
                     "• Hoechstens halb so viele Figuren wie Clips: 12 Clips "
                     "vertragen bis zu 6 Figuren. Bei 8 Clips oder weniger reicht "
                     "es, wenn eine Figur mehr als einmal spricht. Ab 11 Figuren "
                     "braucht jede im Schnitt 4 Clips.\n"
                     "• Namen hoechstens 40 Zeichen lang, mit Buchstaben oder "
                     "Ziffern.\n"
                     "• Spuren, die noch \"Stimme\" oder \"Sprecher 2\" heissen, "
                     "richtig benennen.",
                     "DisDubs only splits the scene into parts when the names follow "
                     "these rules. Otherwise the whole scene becomes ONE part for "
                     "one person.\n"
                     "• Give every track a different name. Two tracks with the same "
                     "name (even with different capitals) count as one character.\n"
                     "• At most half as many characters as clips: 12 clips allow up "
                     "to 6 characters. With 8 clips or fewer it's enough that one "
                     "character speaks more than once. Past 10 characters, each "
                     "needs 4 clips on average.\n"
                     "• Keep names to 40 characters or fewer, with letters or "
                     "numbers in them.\n"
                     "• Rename any track still called \"Voice\" or \"Speaker 2\"."),
    "guide_4t":     ("Untertitel und Feinschnitt", "Subtitles and trimming"),
    "guide_4":      ("• Jede Zeile ins Feld \"Untertitel\" tippen - das lesen die "
                     "anderen beim Aufnehmen. Enter speichert und springt zum "
                     "naechsten Clip.\n"
                     "• \"Untertitel ▾\" fuellt sie auch automatisch: von YouTube, "
                     "aus einer SRT/VTT-Datei oder aus dem Ton erkannt.\n"
                     "• Raender eines Clips ziehen kuerzt ihn, S teilt ihn, Entf "
                     "loescht ihn. Strg+Z macht es rueckgaengig.",
                     "• Type each line into the Subtitle box. That's what people "
                     "read while they record. Enter saves and jumps to the next "
                     "clip.\n"
                     "• \"Subtitles ▾\" can fill them in for you: from YouTube, from "
                     "an SRT/VTT file, or recognised from the audio.\n"
                     "• Drag a clip's edges to trim it, S splits it, Del removes "
                     "it. Ctrl+Z undoes."),
    "guide_5t":     ("Bauen und zippen", "Build and zip"),
    "guide_5":      ("• In Schritt 3 \"Mit Video\" angehakt lassen (DisDubs braucht "
                     "das Video), einen Pack-Namen eingeben und \"Pack bauen\" "
                     "klicken.\n"
                     "• Listet DubForge vorher Probleme auf: lesen. Genau daran "
                     "wuerde DisDubs scheitern.\n"
                     "• Danach steht im Fenster \"DisDubs: N Rolle(n)\". Die Zahl "
                     "sollte zu deinen Figuren passen. Steht dort 1, die "
                     "Namensregeln pruefen.\n"
                     "• \"Als ZIP fuer DisDubs\" klicken.",
                     "• In step 3, keep \"With video\" ticked (DisDubs needs the "
                     "video), give the pack a name and click \"Build pack\".\n"
                     "• If DubForge lists problems first, read them. They're "
                     "exactly what DisDubs would trip over.\n"
                     "• When it's done, the window shows \"DisDubs: N part(s)\". "
                     "That number should match your characters. If it says 1, "
                     "check the naming rules.\n"
                     "• Click \"Zip for DisDubs\"."),
    "guide_6t":     ("In DisDubs hinzufuegen", "Add it in DisDubs"),
    "guide_6":      ("• In der DisDubs-Aktivitaet auf Discord in der Lobby "
                     "\"+ Add a scene\" klicken und die .zip hineinziehen. Nicht "
                     "entpacken.\n"
                     "• DisDubs wandelt sie im Hintergrund um (etwa eine Minute je "
                     "Minute Szene), und alle im Raum sehen sie gleichzeitig "
                     "auftauchen.\n"
                     "• Steht dort \"This server limits who can add scenes\", einen "
                     "Server-Admin fragen.",
                     "• In the DisDubs activity on Discord, click \"+ Add a scene\" "
                     "in the lobby and drop the .zip in. Don't unzip it.\n"
                     "• DisDubs converts it in the background (about a minute per "
                     "minute of scene), and everyone in the room sees it appear at "
                     "the same time.\n"
                     "• If it says \"This server limits who can add scenes\", ask a "
                     "server admin."),
    "guide_keys":   ("Tastatur und Maus", "Keyboard and mouse"),
    "upd_check_btn": ("Nach Updates suchen", "Check for updates"),
    "upd_checking": ("Suche nach Updates ...", "Checking for updates ..."),
    "upd_latest_t": ("Aktuell", "Up to date"),
    "upd_latest":   ("DubForge %s ist die neueste Version.",
                     "DubForge %s is the latest version."),
    "upd_unreach":  ("GitHub war nicht zu erreichen:\n%s\n\nInternet pruefen "
                     "und spaeter noch einmal versuchen.",
                     "Could not reach GitHub:\n%s\n\nCheck the internet "
                     "connection and try again later."),
    "cancel":       ("Abbrechen", "Cancel"),
    "st_cancelled": ("Abgebrochen.", "Cancelled."),
    "dlg_abort_t":  ("Es laeuft noch etwas", "Something is still running"),
    "dlg_abort":    ("Ein Vorgang laeuft noch (%s).\n\nAbbrechen und schliessen?",
                     "A job is still running (%s).\n\nAbort it and close?"),
    "warn_tools":   ("Fehlt: %s. Setup.bat ausfuehren, dann DubForge neu starten.",
                     "Missing: %s. Run Setup.bat, then restart DubForge."),
    "warn_demucs":  ("(nicht installiert - Setup.bat)", "(not installed - Setup.bat)"),
    "ff_ready":     ("ffmpeg bereit (H.264: %s, AAC: %s)",
                     "ffmpeg ready (H.264: %s, AAC: %s)"),
    "dlg_exists_t": ("Pack existiert", "Pack exists"),
    "dlg_exists":   ("Es gibt schon einen Pack '%s'.\n\n"
                     "Ja = ueberschreiben\nNein = als '%s' speichern",
                     "There is already a pack '%s'.\n\n"
                     "Yes = overwrite\nNo = save as '%s'"),
    "dlg_check_t":  ("Vor dem Bauen", "Before building"),
    "dlg_check":    ("Das faellt an dem Pack auf:\n\n%s\n\nTrotzdem bauen?",
                     "Things worth knowing about this pack:\n\n%s\n\nBuild anyway?"),
    "dlg_built_t":  ("Pack gebaut", "Pack built"),
    "dlg_built":    ("%s\n\n%d Clips, %d Sprecher%s",
                     "%s\n\n%d clips, %d speakers%s"),
    "dlg_built_parts": ("  ·  DisDubs: %d Rolle(n)", "  ·  DisDubs: %d part(s)"),
    "btn_zip_now":  ("Als ZIP fuer DisDubs", "Zip for DisDubs"),
    "btn_open_folder": ("Ordner oeffnen", "Open folder"),
    "btn_close":    ("Schliessen", "Close"),
    "dlg_rebuild_t": ("Clips geaendert", "Clips changed"),
    "dlg_rebuild":  ("Die Clips wurden seit dem letzten Bauen geaendert.\n\n"
                     "Erst neu bauen?",
                     "The clips changed since the last build.\n\nRebuild first?"),
    "dlg_voice_zip": ("Das ist ein Clip-Pack ohne Video - DisDubs nimmt nur "
                      "Packs mit Video an.\n'Mit Video' anhaken und neu bauen.",
                      "This is a clip pack without video - DisDubs only accepts "
                      "packs with video.\nTick 'With video' and rebuild."),
    "dlg_long_t":   ("Lange Zeitspanne", "Long time span"),
    "dlg_long":     ("Der Ausschnitt ist %s lang und die Stimmen-Trennung ist an. "
                     "Demucs braucht dafuer auf der CPU leicht 10-20 Minuten.\n\n"
                     "Trotzdem starten?",
                     "The span is %s long and vocal separation is on. On the CPU "
                     "Demucs can easily take 10-20 minutes for that.\n\n"
                     "Start anyway?"),
    "dlg_yt_t":     ("Download fehlgeschlagen", "Download failed"),
    "dlg_yt_upd":   ("\n\nJetzt yt-dlp aktualisieren?", "\n\nUpdate yt-dlp now?"),
    "built_at":     ("gebaut %s  ·  %d Clips", "built %s  ·  %d clips"),
    "stats_parts":  ("DisDubs: %d Rolle(n)", "DisDubs: %d part(s)"),
    "preview_none": ("kein Videobild", "no video frame"),
    "preview_pick": ("Clip waehlen", "select a clip"),
    "st_voc_fail":  ("Stimmen-Trennung fehlgeschlagen - Originalton wird benutzt.",
                     "Vocal separation failed - using the original audio."),
    "st_novideo":   ("Quelle ohne Bild - es wird ein Standbild-Video gebaut.",
                     "Source has no picture - building a still-image video."),
    "st_still":     ("Baue Standbild-Video (Cover oder Karte) ...",
                     "Building still-image video (cover art or card) ..."),
    "dlg_src_t":    ("Quelle waehlen", "Choose the source"),
    "dlg_src_for":  ("Dieser Pack hat kein Video. Bitte die urspruengliche "
                     "Quelle (Video oder Audio) waehlen, aus der er gebaut wurde.",
                     "This pack has no video. Please choose the original source "
                     "(video or audio) it was built from."),
    "st_check":     ("Pruefe Werkzeuge ...", "Checking tools ..."),
    "crash_t":      ("DubForge ist auf einen Fehler gestossen",
                     "DubForge ran into an error"),
    "crash":        ("%s\n\nDetails stehen in dubforge.log neben dem Programm.",
                     "%s\n\nDetails are in dubforge.log next to the program."),
    "btn_play":     ("Anhoeren", "Play"),
    "play_pad":     ("Anlauf ±0,5 s", "Run-up ±0.5 s"),
    "cut_before":   ("Alles davor abschneiden (ab %s)",
                     "Cut off everything before here (from %s)"),
    "cut_after":    ("Alles danach abschneiden (bis %s)",
                     "Cut off everything after here (up to %s)"),
    "dlg_cut_t":    ("Szene kuerzen", "Trim the scene"),
    "sel_cut_out":  ("Markierten Abschnitt herausschneiden (%s - %s)",
                     "Cut out the marked section (%s - %s)"),
    "sel_keep":     ("Nur den markierten Abschnitt behalten (%s - %s)",
                     "Keep only the marked section (%s - %s)"),
    "sel_hint":     ("Markiert: %s - %s (%s). Rechtsklick zum Schneiden.",
                     "Marked: %s - %s (%s). Right-click to cut."),
    "dlg_out_ask":  ("%s werden mittendrin herausgeschnitten, der Rest "
                     "davor und danach wird zusammengesetzt%s.\n\nDas gilt "
                     "fuer Bild und Ton dieser Sitzung. Rueckgaengig holt "
                     "das nicht zurueck, die Quelldatei bleibt aber "
                     "unberuehrt.\n\nJetzt schneiden?",
                     "%s is cut out of the middle and what is left before "
                     "and after is joined%s.\n\nThis applies to the picture "
                     "and the sound of this session. Undo does not bring it "
                     "back, though the source file itself stays "
                     "untouched.\n\nCut now?"),
    "dlg_cut_ask":  ("Aus %s wird ein Ausschnitt von %s - %s werden "
                     "abgeschnitten%s.\n\nDas gilt fuer Bild und Ton dieser "
                     "Sitzung. Rueckgaengig holt das nicht zurueck, die "
                     "Quelldatei bleibt aber unberuehrt.\n\nJetzt schneiden?",
                     "Out of %s the scene becomes a %s span - %s is cut "
                     "off%s.\n\nThis applies to the picture and the sound of "
                     "this session. Undo does not bring it back, though the "
                     "source file itself stays untouched.\n\nCut now?"),
    "dlg_cut_clips": (" und %d Clip(s) fallen weg", " and %d clip(s) fall away"),
    "dlg_cut_short": ("Da bliebe fast nichts uebrig - mindestens %.1f "
                      "Sekunden muessen stehen bleiben.",
                      "That would leave almost nothing - at least %.1f "
                      "seconds have to remain."),
    "st_cut":       ("Szene schneiden ...", "Cutting the scene ..."),
    "st_cut_done":  ("Szene gekuerzt - jetzt %s lang.",
                     "Scene trimmed - %s long now."),
    "log_cut":      ("Szene auf %s - %s gekuerzt (%d Clip(s) weggefallen).",
                     "Scene trimmed to %s - %s (%d clip(s) dropped)."),
    "btn_stop":     ("Stopp", "Stop"),
    "btn_split":    ("Teilen", "Split"),
    "btn_dup":      ("Duplizieren", "Duplicate"),
    "btn_delete":   ("Loeschen", "Delete"),
    "btn_undo":     ("Rueckgaengig", "Undo"),
    "btn_redo":     ("Wiederholen", "Redo"),
    "detect_menu":  ("Erkennung ▾", "Detect ▾"),
    "sep_now":      ("Stimmen jetzt von Musik trennen (Demucs)",
                     "Separate vocals from music now (Demucs)"),
    "dlg_sep_t":    ("Kein Backing-Track", "No backing track"),
    "dlg_sep_ask":  ("Dieser Pack hat keinen _backing_track (Musik ohne Stimmen). "
                     "Ohne ihn laeuft in DubStage und DisDubs kein Ton unter der "
                     "Aufnahme.\n\nJetzt die Stimmen mit Demucs trennen? "
                     "(dauert je nach Laenge einige Minuten)",
                     "This pack has no _backing_track (music without vocals). "
                     "Without it DubStage and DisDubs play no sound under the "
                     "recording.\n\nSeparate the vocals with Demucs now? "
                     "(takes a few minutes depending on length)"),
    "dlg_sep_missing": ("Demucs ist nicht installiert - Setup.bat ausfuehren und "
                        "die Stimmen-Trennung mit installieren.",
                        "Demucs is not installed - run Setup.bat and install "
                        "vocal separation."),
    "st_sep_done":  ("Stimmen getrennt - Backing-Track vorhanden.",
                     "Vocals separated - backing track ready."),
    "sensitivity":  ("Empfindlichkeit", "Sensitivity"),
    "sens_low":     ("niedrig (weniger Clips)", "low (fewer clips)"),
    "sens_norm":    ("normal", "normal"),
    "sens_high":    ("hoch", "high"),
    "sens_vhigh":   ("sehr hoch (mehr Clips)", "very high (more clips)"),
    "maxlen":       ("Max. Cliplaenge", "Max. clip length"),
    "redetect":     ("Jetzt neu erkennen", "Detect again now"),
    "dlg_redetect": ("Neu erkennen ersetzt alle Clips (Untertitel und "
                     "Spurzuordnung gehen verloren - Rueckgaengig geht).\n\n"
                     "Fortfahren?",
                     "Detecting again replaces all clips (subtitles and track "
                     "assignment are lost - Undo works).\n\nContinue?"),
    "subs_menu":    ("Untertitel ▾", "Subtitles ▾"),
    "subs_file":    ("Aus SRT/VTT-Datei uebernehmen ...",
                     "Import from SRT/VTT file ..."),
    "subs_yt":      ("Von YouTube holen (%s)", "Fetch from YouTube (%s)"),
    "subs_clear":   ("Alle Untertitel loeschen", "Clear all subtitles"),
    "subs_asr":     ("Aus dem Ton erkennen (Whisper) ...",
                     "Recognise from the audio (Whisper) ..."),
    "asr_t":        ("Spracherkennung", "Speech recognition"),
    "asr_language": ("Gesprochene Sprache (Code):", "Spoken language (code):"),
    "asr_model":    ("Modell:", "Model:"),
    "asr_device":   ("Geraet:", "Device:"),
    "asr_replace":  ("Vorhandene Untertitel ersetzen", "Replace existing subtitles"),
    "asr_generate": ("Untertitel generieren", "Generate captions"),
    "asr_hint":     ("fr = Franzoesisch, en = Englisch, de = Deutsch, zh = Chinesisch, "
                     "ja = Japanisch.\nDer Text kommt in der gesprochenen Sprache - "
                     "uebersetzt wird nicht.\nErstmalig wird das Modell geladen "
                     "(large-v3: mehrere GB); der Ton bleibt lokal.\n"
                     "Der Pack bekommt zusaetzlich dub_video.srt/.vtt mit dem "
                     "ganzen Transkript.",
                     "fr = French, en = English, de = German, zh = Chinese, "
                     "ja = Japanese.\nThe text comes out in the spoken language - "
                     "nothing is translated.\nFirst use downloads the model "
                     "(large-v3: several GB); the audio stays local.\n"
                     "The pack also gets dub_video.srt/.vtt with the full "
                     "transcript."),
    "asr_language_required": ("Bitte Sprachcode eingeben, z.B. fr fuer Franzoesisch.",
                              "Enter a spoken language code, e.g. fr for French."),
    "asr_empty":    ("Keine Sprache zugeordnet: %s", "No recognized speech mapped to: %s"),
    "asr_error":    ("Spracherkennung fehlgeschlagen. Vorhandene Untertitel "
                     "bleiben erhalten.\n%s",
                     "Speech recognition failed. Existing captions are "
                     "preserved.\n%s"),
    "st_asr":       ("Spracherkennung ...", "Recognising speech ..."),
    "subs_over_t":  ("Untertitel", "Subtitles"),
    "subs_over":    ("%d Cues gefunden.\n\nAuch Clips ueberschreiben, die "
                     "schon einen Untertitel haben?\n(Nein = nur leere fuellen)",
                     "Found %d cues.\n\nAlso overwrite clips that already have "
                     "a subtitle?\n(No = fill empty ones only)"),
    "subs_done":    ("Untertitel: %d Clips befuellt.", "Subtitles: %d clips filled."),
    "subs_none":    ("Keine Untertitel gefunden.", "No subtitles found."),
    "subs_notyt":   ("Dafuer muss die Quelle ein YouTube-Link sein.",
                     "The source has to be a YouTube link for that."),
    "st_subs":      ("Hole Untertitel ...", "Fetching subtitles ..."),
    "dlg_sub_t":    ("Untertitel-Datei waehlen", "Choose a subtitle file"),
    "dlg_sub_filter": ("Untertitel", "Subtitles"),
    "menu_rename":  ("Spur umbenennen ...", "Rename track ..."),
    "menu_color":   ("Farbe wechseln", "Change colour"),
    "menu_up":      ("Nach oben", "Move up"),
    "menu_down":    ("Nach unten", "Move down"),
    "menu_del":     ("Spur loeschen", "Delete track"),
    "menu_sel_all": ("Alle Clips dieser Spur anhoeren", "Play this track"),
    "dlg_track_t":  ("Spur", "Track"),
    "dlg_track_name": ("Name des Sprechers:", "Speaker name:"),
    "dlg_track_del": ("Spur '%s' mit %d Clips loeschen?",
                      "Delete track '%s' and its %d clips?"),
    "stats":        ("%d Clips, %d Spuren, %d ohne Untertitel, %s gesprochen",
                     "%d clips, %d tracks, %d without subtitle, %s spoken"),
    "overlap_note": ("%d Ueberschneidungen in derselben Spur",
                     "%d overlaps within the same track"),

    # --- Schritt 3
    "s3":           ("Pack bauen", "Build the pack"),
    "pack_name":    ("Pack-Name:", "Pack name:"),
    "author":       ("Autor:", "Author:"),
    "is_dub":       ("Mit Video (fuer DubStage / DisDubs)",
                     "With video (for DubStage / DisDubs)"),
    "vheight":      ("Video-Hoehe:", "Video height:"),
    "target_dir":   ("Zielordner:", "Target folder:"),
    "browse":       ("Waehlen", "Browse"),
    "build":        ("Pack bauen", "Build pack"),
    "zip":          ("Als ZIP fuer DisDubs", "Zip for DisDubs"),
    "install":      ("In Zielordner kopieren", "Copy to target folder"),
    "open_out":     ("Pack-Ordner oeffnen", "Open pack folder"),
    "log_show":     ("Protokoll ▸", "Log ▸"),
    "log_hide":     ("Protokoll ▾", "Log ▾"),

    # --- Status / Log
    "ready":        ("Bereit.", "Ready."),
    "missing":      ("FEHLT: %s  ->  bitte Setup.bat ausfuehren.",
                     "MISSING: %s  ->  please run Setup.bat."),
    "yes":          ("ja", "yes"),
    "no_caps":      ("NEIN", "NO"),

    "st_download":  ("Lade Video ...", "Downloading video ..."),
    "st_trim":      ("Schneide Zeitspanne ...", "Cutting the time span ..."),
    "st_open":      ("Oeffne Pack ...", "Opening pack ..."),
    "st_audio":     ("Ton extrahieren ...", "Extracting audio ..."),
    "st_demucs":    ("Trenne Stimmen von Musik (Demucs, dauert) ...",
                     "Separating vocals from music (Demucs, takes a while) ..."),
    "st_wave":      ("Analysiere Wellenform ...", "Analysing waveform ..."),
    "st_detect":    ("Suche Clips ...", "Looking for clips ..."),
    "st_done_an":   ("Fertig analysiert.", "Analysis finished."),
    "st_opened":    ("Pack geoeffnet: %d Clips auf %d Spuren.",
                     "Pack opened: %d clips on %d tracks."),
    "st_clip":      ("Exportiere Clip %d/%d ...", "Exporting clip %d/%d ..."),
    "st_backing":   ("Schreibe _backing_track ...", "Writing _backing_track ..."),
    "st_video":     ("Konvertiere Video (dauert am laengsten) ...",
                     "Converting the video (this takes the longest) ..."),
    "st_video_copy": ("Uebernehme Video aus dem Pack ...",
                      "Reusing the video from the pack ..."),
    "st_zip":       ("Packe ZIP ...", "Zipping ..."),
    "st_built":     ("Pack gebaut: %s", "Pack built: %s"),
    "st_zipped":    ("ZIP geschrieben: %s", "ZIP written: %s"),
    "log_len":      ("Laenge: %.2f s", "Length: %.2f s"),
    "log_voc_ok":   ("Vocals getrennt.", "Vocals separated."),
    "log_voc_fail": ("Demucs fehlgeschlagen (%s) - nutze den Originalton.",
                     "Demucs failed (%s) - falling back to the original audio."),
    "log_found":    ("%d Clips gefunden.", "Found %d clips."),
    "log_redet":    ("Neu erkannt: %d Clips.", "Detected again: %d clips."),
    "log_copied":   ("Kopiert nach: %s", "Copied to: %s"),
    "log_noplay":   ("Wiedergabe nicht moeglich: %s", "Playback not possible: %s"),
    "log_backend":  ("Wiedergabe ueber %s.", "Playback via %s."),
    "st_playing":   ("Spiele %.1f s ...", "Playing %.1f s ..."),
    "log_novoc":    ("Hinweis: der wieder geoeffnete Pack enthaelt keine "
                     "getrennten Vocals - Vorschau und Erkennung nutzen den "
                     "Originalton.",
                     "Note: a reopened pack carries no separated vocals - "
                     "preview and detection use the original audio."),
    "log_nobacking": ("Kein _backing_track im Pack.", "No _backing_track in the pack."),

    # --- Dialoge
    "dlg_busy_t":   ("Moment", "One moment"),
    "dlg_busy":     ("Es laeuft gerade schon etwas.",
                     "Something is already running."),
    "dlg_err":      ("Fehler", "Error"),
    "dlg_missing_t": ("Fehlt", "Missing"),
    "dlg_no_src":   ("Bitte einen Link oder eine Datei angeben.",
                     "Please provide a link or a file."),
    "dlg_time_t":   ("Zeitangabe", "Time value"),
    "dlg_time_order": ("'Bis' muss groesser als 'Von' sein.",
                       "'To' must be greater than 'From'."),
    "dlg_first_t":  ("Erst analysieren", "Analyse first"),
    "dlg_first":    ("Bitte zuerst eine Quelle laden und analysieren.",
                     "Please load and analyse a source first."),
    "dlg_noclips_t": ("Keine Clips", "No clips"),
    "dlg_noclips":  ("Es gibt noch keine Clips.", "There are no clips yet."),
    "dlg_done_t":   ("Fertig", "Finished"),
    "dlg_done":     ("Pack liegt in:\n%s\n\nJetzt in den Zielordner kopieren?",
                     "Pack is located at:\n%s\n\nCopy it to the target folder now?"),
    "dlg_zip_done": ("ZIP fuer DisDubs:\n%s\n\nOrdner oeffnen?",
                     "ZIP for DisDubs:\n%s\n\nOpen the folder?"),
    "dlg_nobuild_t": ("Noch nichts da", "Nothing there yet"),
    "dlg_nobuild":  ("Bitte zuerst 'Pack bauen'.", "Please use 'Build pack' first."),
    "dlg_notgt_t":  ("Zielordner fehlt", "Target folder missing"),
    "dlg_notgt":    ("Es ist kein Zielordner gesetzt.\n\n"
                     "Oben einen Ordner waehlen, in den der fertige Pack "
                     "kopiert werden soll.",
                     "No target folder is set.\n\n"
                     "Choose a folder above to copy the finished pack into."),
    "dlg_copyfail": ("Kopieren fehlgeschlagen", "Copying failed"),
    "dlg_copied_t": ("Kopiert", "Copied"),
    "dlg_copied":   ("Kopiert nach:\n%s\n\nOrdner oeffnen?",
                     "Copied to:\n%s\n\nOpen the folder?"),
    "dlg_video_t":  ("Video oder Audio waehlen", "Choose video or audio"),
    "dlg_filter":   ("Video/Audio", "Video/audio"),
    "dlg_allfiles": ("Alle Dateien", "All files"),
    "dlg_target_t": ("Zielordner waehlen", "Choose the target folder"),
    "dlg_pack_t":   ("Pack-Ordner waehlen", "Choose a pack folder"),
    "dlg_unsaved_t": ("Ungebaute Aenderungen", "Unbuilt changes"),
    "dlg_unsaved":  ("Die Clips wurden seit dem letzten Bauen geaendert.\n"
                     "Trotzdem schliessen?",
                     "The clips changed since the last build.\nClose anyway?"),
    "dlg_replace_t": ("Neu laden", "Load again"),
    "dlg_replace":  ("Es sind schon Clips da. Neu laden ersetzt sie.\n\n"
                     "Fortfahren?",
                     "There are clips already. Loading again replaces them.\n\n"
                     "Continue?"),

    # --- Dateien im Pack
    "ts_head":      ("# %s\n# Uebersicht der Clips\n#\n"
                     "# Datei | Startzeit im Video (Sekunden) | Laenge | "
                     "Sprecher | Untertitel\n",
                     "# %s\n# Overview of the clips\n#\n"
                     "# File | start time in the video (seconds) | length | "
                     "speaker | subtitle\n"),
    "readme":       ("Pack: %s\nTyp: %s\nClips: %d\nSprecher: %s\n\n"
                     "Mit DubStage oeffnen und die Szene selbst einsprechen,\n"
                     "oder als ZIP in DisDubs hochladen.\n",
                     "Pack: %s\nType: %s\nClips: %d\nSpeakers: %s\n\n"
                     "Open it in DubStage and dub the scene yourself,\n"
                     "or upload it to DisDubs as a ZIP.\n"),
    "readme_dub":   ("\nDie Startzeit jedes Clips steht im Dateinamen\n"
                     "(z.B. 07_Snake_44-048 = Sprecher Snake, 44.048 Sekunden)\n"
                     "und in _TIMESTAMPS.txt. Untertitel liegen in _captions.json.\n"
                     "_dubforge.json ist das Projekt - damit laesst sich der Pack\n"
                     "in DubForge weiterbearbeiten.\n",
                     "\nEach clip's start time is in its file name\n"
                     "(e.g. 07_Snake_44-048 = speaker Snake, 44.048 seconds)\n"
                     "and in _TIMESTAMPS.txt. Subtitles live in _captions.json.\n"
                     "_dubforge.json is the project - reopen the pack in\n"
                     "DubForge to keep editing it.\n"),
    "type_dub":     ("Dub-Pack", "Dub pack"),
    "type_voice":   ("Clip-Pack", "Clip pack"),

    # --- Update
    "upd_head":     ("Version %s ist da", "Version %s is out"),
    "upd_sub":      ("Du hast %s", "You have %s"),
    "upd_more":     ("Was ist neu", "What's new"),
    "upd_less":     ("Zuklappen", "Collapse"),
    "upd_now":      ("Jetzt aktualisieren", "Update now"),
    "upd_later":    ("Spaeter", "Later"),
    "upd_page":     ("Auf GitHub", "On GitHub"),
    "upd_nonotes":  ("Zu dieser Version wurde kein Text hinterlegt.",
                     "No description was published for this version."),
    "upd_ask_t":    ("Update einspielen?", "Install update?"),
    "upd_ask":      ("DubForge und DubStage werden auf %s aktualisiert.\n\n"
                     "Die App schliesst sich, die Dateien werden getauscht "
                     "und die App startet neu.\n"
                     "Packs, Aufnahmen und Einstellungen bleiben unberuehrt.\n\n"
                     "Fortfahren?",
                     "DubForge and DubStage will be updated to %s.\n\n"
                     "The app closes, the files are replaced and the app "
                     "starts again.\n"
                     "Packs, recordings and settings are left untouched.\n\n"
                     "Continue?"),
    "upd_dl":       ("Lade %s ... %d%%", "Downloading %s ... %d%%"),
    "upd_check":    ("Pruefe das Archiv ...", "Checking the archive ..."),
    "upd_swap":     ("Tausche Dateien - die App startet gleich neu ...",
                     "Replacing files - the app will restart shortly ..."),
    "upd_fail_t":   ("Update fehlgeschlagen", "Update failed"),
    "upd_fail":     ("Es hat nicht geklappt:\n\n%s\n\n"
                     "Du kannst die Version auch von Hand von der "
                     "Release-Seite laden.",
                     "It did not work:\n\n%s\n\n"
                     "You can also download the version by hand from the "
                     "release page."),
}


def t(key, *args):
    pair = T.get(key)
    if not pair:
        return key
    text = pair[1] if LANG == "en" else pair[0]
    return text % args if args else text


# ==========================================================================
def load_cfg():
    try:
        with open(CFG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cfg(cfg):
    try:
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def _is_text_widget(w):
    return isinstance(w, (tk.Entry, ttk.Entry, tk.Text, ttk.Spinbox,
                          ttk.Combobox, tk.Spinbox))


# ==========================================================================
class App(tk.Tk):

    def __init__(self):
        super().__init__()
        appwin.set_icon(self, "DubForge")
        # Mit DPI-Bewusstsein (siehe _main) zeichnet Tk in echten Pixeln:
        # Schriften wachsen von selbst mit, Pixelmasse rechnet px() um.
        # When DPI aware (see _main) Tk draws in real pixels: fonts follow on
        # their own, pixel sizes go through px().
        try:
            _apply_scale(self.winfo_fpixels("1i") / 96.0)
        except Exception:
            _apply_scale(1.0)
        _settle_fonts(self)
        self.cfg = load_cfg()
        set_lang(self.cfg.get("lang") or pc.system_lang())

        # Fensterhoehe an den Bildschirm anpassen; darunter scrollt die Seite.
        # Fit the window to the screen; below that the page scrolls.
        sh = self.winfo_screenheight()
        self.geometry(self._saved_geometry() or
                      "%dx%d" % (px(1320), min(px(960), max(px(560), sh - px(130)))))
        self.minsize(px(1040), px(520))
        self.configure(bg=BG)

        self.msgq = queue.Queue()
        self.busy = False
        self.busy_what = ""
        self.player = None
        self._logfile = None
        try:
            self._logfile = open(LOG_PATH, "w", encoding="utf-8")
            self._logfile.write("DubForge %s  -  %s\n" % (upd.VERSION, time.ctime()))
        except Exception:
            self._logfile = None
        self.report_callback_exception = self._tk_exception

        pc.sweep_temp("dubforge_", max_age_h=24)
        self.work = tempfile.mkdtemp(prefix="dubforge_")
        atexit.register(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.have_ffmpeg = True
        self.have_demucs = True
        self.have_ytdlp = True
        self.built_dub = True
        self.built_info = None       # (time, clips) / letzter Bau
        self._auto_detect_ok = False # Regler duerfen frisch erkennen
        self.video_path = None
        self.video_has_stream = False
        self.video_from_pack = False   # dub_video aus einem Pack: kopieren statt neu kodieren
        self.audio_path = None       # kompletter Ton / full audio
        self.vocals_path = None      # nur Stimmen / vocals only
        self.backing_path = None     # alles ausser Stimmen / everything else
        self.wave_data = []
        self.wave_sr = 8000
        self.duration = 0.0
        self.src_offset = 0.0        # Start des Ausschnitts im Original / offset in the source
        self.source_url = ""

        # Spuren und Clips / tracks and clips
        # track: {'name': str, 'color': str}
        # clip:  {'start': float, 'end': float, 'track': int, 'caption': str}
        self.tracks = []
        self.clips = []
        self.selected = None
        self._caption_for = None
        self.transcript = None       # Whisper-Ergebnis zur Sitzung / for this session
        self._remap_key = None
        self._ytdlp_age = None
        self.built_path = None
        self.dirty = False

        self._undo = []
        self._redo = []

        self.upd_info = None        # gefundenes Release / found release
        self.upd_open = False       # Changelog aufgeklappt?
        self.upd_busy = False
        self.upd_dismissed = False


        self.view_a = 0.0
        self.view_b = 1.0
        self._drag = None
        self._peak_cache = (None, None)
        self._syncing = False
        self._play = None            # (wall_t0, start, end)
        self._play_token = 0
        self._pending_play = None
        self._play_frames = None
        self._play_frame_idx = -1
        self.playhead = None
        self.sel_span = None         # markierter Abschnitt / marked span
        self._preview_job = None
        self._preview_img = None
        self._preview_key = None
        self._preview_cache = {}

        self._build_style()
        self._init_vars()
        self._build_ui()
        self.title(t("title") + "   ·   v" + upd.VERSION)
        # Mausrad global: die Seite scrollt, ausser ueber Widgets, die
        # selbst scrollen (siehe _wheel). / page scroll, see _wheel
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<Button-4>", self._wheel)
        self.bind("<Button-5>", self._wheel)
        self._pump_id = self.after(80, self._pump)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Key>", self._on_key)
        self.after(50, self._check_tools_async)
        self._upd_id = self.after(1200, self._check_update)

    def _saved_geometry(self):
        """Gespeicherte Fenstergroesse, umgerechnet, falls sie unter einer
        anderen Skalierung gespeichert wurde (z.B. vor der DPI-Umstellung).
        The saved window size, converted if it was stored at another scale."""
        geo = self.cfg.get("geometry")
        if not geo:
            return None
        m = re.match(r"^(\d+)x(\d+)([+-]-?\d+[+-]-?\d+)?$", str(geo))
        if not m:
            return None
        f = UI_SCALE / float(self.cfg.get("ui_scale") or 1.0)
        if abs(f - 1.0) < 0.01:
            return geo
        return "%dx%d%s" % (int(int(m.group(1)) * f), int(int(m.group(2)) * f),
                            m.group(3) or "")

    # -------------------------------------------------- Variablen (einmalig)
    def _init_vars(self):
        c = self.cfg
        self.lang_var = tk.StringVar(value=LANG_NAMES.get(LANG, "Deutsch"))
        self.src_mode = tk.StringVar(value=c.get("src_mode", "url"))
        self.url_var = tk.StringVar(value=c.get("last_url", ""))
        self.t_start = tk.StringVar(value=c.get("t_start", ""))
        self.t_end = tk.StringVar(value=c.get("t_end", ""))
        self.sep_var = tk.BooleanVar(value=c.get("separate", True))
        self.sens = tk.DoubleVar(value=c.get("sens", 1.0))
        self.maxlen = tk.DoubleVar(value=c.get("maxlen", 6.0))
        self.play_pad = tk.BooleanVar(value=bool(c.get("play_pad", True)))
        self.pack_name = tk.StringVar(value=c.get("pack_name", "Mein_Pack"))
        self.author = tk.StringVar(value=c.get("author", ""))
        self.is_dub = tk.BooleanVar(value=c.get("is_dub", True))
        self.vheight = tk.StringVar(value=c.get("vheight", "720"))
        self.target_dir = tk.StringVar(value=c.get("target_dir", ""))
        self.caption_var = tk.StringVar(value="")
        self.asr_language = tk.StringVar(value=c.get("asr_language", ""))
        self.asr_model = tk.StringVar(value=c.get("asr_model", "large-v3"))
        self.asr_device = tk.StringVar(value=c.get("asr_device", "cpu"))
        self.asr_replace = tk.BooleanVar(value=False)
        self.track_var = tk.StringVar(value="")
        self.start_var = tk.StringVar(value="")
        self.end_var = tk.StringVar(value="")
        # Auf niedrigen Bildschirmen startet das Protokoll eingeklappt.
        # On short screens the log starts collapsed.
        self.log_open = bool(c.get("log_open", self.winfo_screenheight() >= 900))

    # ------------------------------------------------------------------ UI
    def _build_style(self):
        s = ttk.Style(self)
        try:
            s.theme_use("clam")
        except Exception:
            pass

        # Nicht jede Tk-Fassung kennt jede Farboption. Ein unbekannter Name
        # wuerde sonst beim Start eine Ausnahme werfen - fuer reine Optik ist
        # das zu teuer. Schlaegt eine Zeile fehl, bleibt es bei der Vorgabe.
        # Not every Tk build knows every colour option. An unknown name would
        # raise on startup - too steep a price for looks alone. If a line
        # fails, that style simply keeps its default.
        def cfg(style, **kw):
            try:
                s.configure(style, **kw)
            except Exception:
                pass

        def mp(style, **kw):
            try:
                s.map(style, **kw)
            except Exception:
                pass

        def lay(style, spec):
            try:
                s.layout(style, spec)
            except Exception:
                pass

        # Aufbau: Seite (PAGE), darauf je Schritt eine Tafel (PANEL). Die
        # Grundfarbe aller Widgets ist die Tafel - was direkt auf der Seite
        # liegt, nimmt die Page-Stile.
        # Layout: the page, one panel per step on it. Every widget defaults to
        # the panel colour; whatever sits on the page itself uses Page styles.
        cfg(".", background=PANEL, foreground=INK, fieldbackground=FIELD,
            bordercolor=LINE, lightcolor=PANEL, darkcolor=PANEL,
            troughcolor=FIELD, selectbackground=AMBER,
            selectforeground=AMBER_INK, insertcolor=INK, focuscolor=AMBER,
            font=(FONT, 10))
        cfg("TFrame", background=PANEL)
        cfg("Page.TFrame", background=PAGE)
        cfg("Card.TFrame", background=PANEL)
        cfg("TLabel", background=PANEL, foreground=INK)
        cfg("Card.TLabel", background=PANEL, foreground=INK)
        cfg("Dim.TLabel", background=PANEL, foreground=INK_FAINT, font=(FONT, 9))
        cfg("Field.TLabel", background=PANEL, foreground=INK_DIM)
        cfg("Step.TLabel", background=PANEL, foreground=INK, font=(SLATE, 13))
        cfg("Stats.TLabel", background=PANEL, foreground=INK_DIM, font=(FONT, 9))
        cfg("Cast.TLabel", background=PANEL, foreground=WARN, font=(FONT, 9))
        cfg("Insp.TLabel", background=PANEL, foreground=INK, font=(SLATE, 12))
        cfg("Page.TLabel", background=PAGE, foreground=INK)
        cfg("PageDim.TLabel", background=PAGE, foreground=INK_FAINT)
        cfg("App.TLabel", background=PAGE, foreground=INK, font=(SLATE, 19))
        cfg("Head.TLabel", background=PAGE, foreground=INK, font=(SLATE, 19))
        cfg("Tag.TLabel", background=PAGE, foreground=INK_FAINT, font=(FONT, 10))
        cfg("Status.TLabel", background=PANEL, foreground=INK_DIM, font=(FONT, 9))
        cfg("Built.TLabel", background=PANEL, foreground=GOOD, font=(FONT, 9))
        cfg("Warn.TLabel", background=WARN_BG, foreground=WARN,
            padding=(px(12), px(7)), font=(FONT_SB, 10))

        # Knoepfe: flach, Hoehe durch hellere Flaeche. Bernstein nur fuer die
        # eine Hauptsache je Schritt.
        # Buttons: flat, raised by a lighter surface. Amber only for the one
        # main thing per step.
        # width=-4: hoechstens 4 Zeichen Mindestbreite statt 11 - sonst
        # blaeht ttk kurze Knoepfe wie "Split" auf. / minimum 4 chars, not 11
        cfg("TButton", background=LIFT, foreground=INK, width=-4,
            padding=(px(12), px(6)), borderwidth=0, relief="flat",
            focusthickness=1, focuscolor=AMBER_DEEP, font=(FONT, 10))
        mp("TButton",
           background=[("disabled", PANEL), ("pressed", LINE),
                       ("active", LIFT_HI)],
           foreground=[("disabled", INK_FAINT)],
           focuscolor=[("disabled", PANEL)])
        cfg("Small.TButton", padding=(px(9), px(4)))
        for name in ("Accent", "Go"):
            cfg(name + ".TButton", background=AMBER, foreground=AMBER_INK,
                padding=(px(16), px(7)), font=(FONT_SB, 10),
                focuscolor=AMBER_INK)
            mp(name + ".TButton",
               background=[("disabled", LIFT), ("pressed", AMBER_DEEP),
                           ("active", AMBER_HI)],
               foreground=[("disabled", INK_FAINT)])
        cfg("Ghost.TButton", background=PANEL, foreground=INK_DIM,
            padding=(px(9), px(5)), focuscolor=AMBER_DEEP)
        mp("Ghost.TButton",
           background=[("disabled", PANEL), ("pressed", LIFT),
                       ("active", LIFT)],
           foreground=[("disabled", INK_FAINT), ("active", INK)])
        cfg("PageGhost.TButton", background=PAGE, foreground=INK_DIM,
            padding=(px(10), px(5)), focuscolor=AMBER_DEEP)
        mp("PageGhost.TButton",
           background=[("pressed", LIFT), ("active", PANEL)],
           foreground=[("active", INK)])
        cfg("Tool.TButton", background=LIFT, foreground=INK,
            padding=(px(9), px(3)), font=(FONT, 12))
        mp("Tool.TButton",
           background=[("disabled", "#1d1f23"), ("pressed", LINE),
                       ("active", LIFT_HI)],
           foreground=[("disabled", "#5a5f67")])
        # Ohne das grosse Dreieck von clam; der Pfeil steht im Text (▾).
        # Without clam's big triangle; the arrow is part of the text.
        lay("TMenubutton",
            [("Menubutton.border", {"sticky": "nswe", "children": [
                ("Menubutton.padding", {"sticky": "nswe", "children": [
                    ("Menubutton.label", {"sticky": "nswe"})]})]})])
        cfg("TMenubutton", background=LIFT, foreground=INK,
            padding=(px(11), px(6)), borderwidth=0, relief="flat")
        mp("TMenubutton",
           background=[("disabled", PANEL), ("pressed", LINE),
                       ("active", LIFT_HI)],
           foreground=[("disabled", INK_FAINT)])

        # Eingabefelder liegen tiefer als die Tafel; der Rahmen leuchtet im
        # Fokus bernsteinfarben - so sieht man, wo die Tastatur gerade ist.
        # Fields sit below the panel; the frame turns amber with focus so it
        # is plain where the keyboard is.
        field = dict(fieldbackground=FIELD, foreground=INK, insertcolor=INK,
                     bordercolor=LINE, lightcolor=FIELD, darkcolor=FIELD,
                     padding=(px(7), px(5)))
        cfg("TEntry", **field)
        # "readonly" und "disabled" haben eigene Farben, die configure()
        # nicht erreicht - sonst wird das Feld hell und der Text unsichtbar.
        # "readonly" and "disabled" carry their own colours configure() never
        # reaches - the field would turn light and swallow its own text.
        mp("TEntry",
           fieldbackground=[("readonly", PANEL), ("disabled", PANEL)],
           foreground=[("readonly", INK_DIM), ("disabled", INK_FAINT)],
           bordercolor=[("focus", AMBER), ("hover", "#40454d")],
           lightcolor=[("focus", AMBER_DEEP)], darkcolor=[("focus", AMBER_DEEP)])
        # Comboboxen: der Zustand "readonly" hat eigene Farben, die
        # configure() nicht erreicht - deshalb zusaetzlich map().
        # Comboboxes: the "readonly" state has its own colours that
        # configure() never reaches - hence the extra map().
        cfg("TCombobox", background=FIELD, arrowcolor=INK_DIM,
            arrowsize=px(11), selectbackground=FIELD, selectforeground=INK,
            **field)
        mp("TCombobox",
           fieldbackground=[("readonly", FIELD), ("disabled", PANEL)],
           background=[("readonly", FIELD), ("active", FIELD)],
           foreground=[("readonly", INK), ("disabled", INK_FAINT)],
           selectbackground=[("readonly", FIELD), ("focus", FIELD)],
           selectforeground=[("readonly", INK), ("focus", INK)],
           bordercolor=[("focus", AMBER), ("hover", "#40454d")],
           arrowcolor=[("active", AMBER), ("disabled", LINE)])
        self.option_add("*TCombobox*Listbox.background", LIFT)
        self.option_add("*TCombobox*Listbox.foreground", INK)
        self.option_add("*TCombobox*Listbox.selectBackground", AMBER)
        self.option_add("*TCombobox*Listbox.selectForeground", AMBER_INK)
        self.option_add("*TCombobox*Listbox.borderWidth", 0)
        self.option_add("*TCombobox*Listbox.font", (FONT, 10))
        cfg("TSpinbox", background=FIELD, arrowcolor=INK_DIM,
            arrowsize=px(9), **field)
        mp("TSpinbox",
           fieldbackground=[("readonly", FIELD), ("disabled", PANEL)],
           background=[("active", FIELD), ("readonly", FIELD)],
           foreground=[("disabled", INK_FAINT)],
           bordercolor=[("focus", AMBER)],
           arrowcolor=[("active", AMBER), ("disabled", LINE)])

        # Kaestchen und Punkte: clam faerbt sie beim Ueberfahren hell ein,
        # dann steht dunkler Text auf weissem Grund. Alle Zustaende setzen.
        # Check boxes and radio dots: clam lightens them on hover, leaving
        # dark text on white. Spell out every state.
        for kind in ("TCheckbutton", "TRadiobutton"):
            cfg(kind, background=PANEL, foreground=INK, indicatorsize=px(13),
                indicatorbackground=FIELD, indicatorforeground=AMBER_INK,
                indicatormargin=(0, 0, px(7), 0), upperbordercolor="#454a52",
                lowerbordercolor="#454a52", focuscolor=PANEL,
                padding=(px(2), px(3)))
            mp(kind,
               background=[("active", PANEL), ("pressed", PANEL)],
               foreground=[("disabled", INK_FAINT), ("active", INK)],
               indicatorbackground=[("selected", AMBER), ("pressed", AMBER),
                                    ("active", LIFT_HI), ("disabled", PANEL)],
               indicatorforeground=[("selected", AMBER_INK),
                                    ("disabled", INK_FAINT)],
               upperbordercolor=[("selected", AMBER), ("active", INK_FAINT)],
               lowerbordercolor=[("selected", AMBER), ("active", INK_FAINT)])

        # Umschalter fuer die Quelle: zwei Kacheln statt zweier Punkte.
        # Source switch: two tiles instead of two radio dots.
        lay("Seg.TRadiobutton",
            [("Radiobutton.padding", {"sticky": "nswe", "children": [
                ("Radiobutton.label", {"sticky": "nswe"})]})])
        cfg("Seg.TRadiobutton", background=FIELD, foreground=INK_FAINT,
            padding=(px(12), px(5)), anchor="center", font=(FONT, 10))
        mp("Seg.TRadiobutton",
           background=[("selected", LIFT_HI), ("active", LIFT)],
           foreground=[("selected", INK), ("active", INK_DIM),
                       ("disabled", LINE)])

        # Liste: vertieft, ruhige Zeilen im Wechsel, Kopf ohne Kanten.
        # List: recessed, quiet alternating rows, a heading without edges.
        cfg("Treeview", background=FIELD, fieldbackground=FIELD,
            foreground=INK, rowheight=px(27), borderwidth=0, relief="flat",
            font=(FONT, 10))
        lay("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        cfg("Treeview.Heading", background=PANEL, foreground=INK_FAINT,
            relief="flat", borderwidth=0, padding=(px(6), px(5)),
            font=(FONT_SB, 9))
        # Spaltenkopf wird beim Ueberfahren sonst weiss.
        # Otherwise the column heading turns white on hover.
        mp("Treeview.Heading",
           background=[("active", PANEL), ("pressed", PANEL)],
           foreground=[("active", INK_DIM), ("pressed", INK_DIM)],
           relief=[("active", "flat"), ("pressed", "flat")])
        mp("Treeview", background=[("selected", SEL_ROW)],
           foreground=[("selected", INK)])

        cfg("TProgressbar", background=AMBER, troughcolor=FIELD,
            bordercolor=FIELD, lightcolor=AMBER, darkcolor=AMBER,
            borderwidth=0, thickness=px(5))
        cfg("TSeparator", background=LINE)
        cfg("TPanedwindow", background=PAGE)

        # Schmale Scrollbalken ohne Pfeile.
        # Slim scrollbars without arrows.
        for orient, side in (("Vertical", "ns"), ("Horizontal", "we")):
            lay(orient + ".TScrollbar",
                [(orient + ".Scrollbar.trough", {"sticky": side, "children": [
                    (orient + ".Scrollbar.thumb",
                     {"expand": "1", "sticky": "nswe"})]})])
            cfg(orient + ".TScrollbar", background="#33373e",
                troughcolor=PANEL, bordercolor=PANEL, lightcolor="#33373e",
                darkcolor="#33373e", arrowsize=px(9), gripcount=0,
                borderwidth=0)
            mp(orient + ".TScrollbar",
               background=[("pressed", AMBER_DEEP), ("active", "#454a52")],
               lightcolor=[("pressed", AMBER_DEEP), ("active", "#454a52")],
               darkcolor=[("pressed", AMBER_DEEP), ("active", "#454a52")])
        cfg("Page.Vertical.TScrollbar", troughcolor=PAGE, bordercolor=PAGE)

        # Schieberegler: schmale Spur, Griff hebt sich unter der Maus.
        # The slider handle is drawn from "background", which would go light
        # on hover as well - every state is set.
        cfg("TScale", background="#3a3f47", troughcolor=FIELD,
            bordercolor=FIELD, lightcolor="#3a3f47", darkcolor="#3a3f47",
            gripcount=0, sliderlength=px(40), sliderthickness=px(10),
            troughrelief="flat", borderwidth=0)
        mp("TScale",
           background=[("disabled", LINE), ("pressed", AMBER),
                       ("active", "#4a5058")],
           lightcolor=[("pressed", AMBER), ("active", "#4a5058")],
           darkcolor=[("pressed", AMBER), ("active", "#4a5058")])

        cfg("Ban.TFrame", background=BAN)
        cfg("Ban.TLabel", background=BAN, foreground=INK)
        cfg("BanHead.TLabel", background=BAN, foreground=AMBER,
            font=(SLATE, 12))
        cfg("BanDim.TLabel", background=BAN, foreground=INK_DIM)
        cfg("Ban.TButton", background="#3a3222", foreground=INK,
            padding=(px(10), px(5)), borderwidth=0, focuscolor=AMBER_DEEP)
        mp("Ban.TButton", background=[("active", "#4a402b")])

    def _menu(self, parent):
        return tk.Menu(parent, tearoff=0, bg=LIFT, fg=INK,
                       activebackground=AMBER, activeforeground=AMBER_INK,
                       selectcolor=AMBER, disabledforeground=INK_FAINT,
                       relief="flat", bd=0, font=(FONT, 10))

    # --------------------------------------------------------- Bausteine
    def _card(self, parent, number, title, expand=False):
        """Tafel mit nummeriertem Kopf. Gibt (Inhalt, Kopfzeile) zurueck.
        A panel with a numbered head. Returns (body, head)."""
        card = ttk.Frame(parent, style="Card.TFrame",
                         padding=(px(16), px(12), px(16), px(14)))
        card.pack(fill="both" if expand else "x", expand=expand,
                  pady=(0, px(10)))
        head = ttk.Frame(card)
        head.pack(fill="x", pady=(0, px(10)))
        if number:
            # Eckig wie Klappe und Filmbild / square like slates and frames
            n = px(24)
            badge = tk.Canvas(head, width=n, height=n, bg=PANEL,
                              highlightthickness=0, takefocus=0)
            badge.create_rectangle(1, 1, n - 1, n - 1, outline=AMBER_DEEP)
            badge.create_text(n / 2, n / 2 + 1, text=str(number), fill=AMBER,
                              font=(SLATE, 11))
            badge.pack(side="left", padx=(0, px(10)))
        ttk.Label(head, text=title, style="Step.TLabel").pack(side="left")
        body = ttk.Frame(card)
        body.pack(fill="both", expand=True)
        return body, head

    def _mark(self, parent):
        """Die Klappe aus dem DisDubs-Logo, klein: das Werkzeug gehoert dazu.
        The clapperboard from DisDubs' cover, small: this tool belongs to it."""
        w, h = px(30), px(26)
        cv = tk.Canvas(parent, width=w, height=h, bg=PAGE,
                       highlightthickness=0, takefocus=0)
        stick = px(8)
        cv.create_rectangle(0, stick + px(2), w, h, fill=LIFT, outline=LINE)
        cv.create_rectangle(0, 0, w, stick, fill=LIFT, outline="")
        k = px(6)
        x = -px(2)
        while x < w:
            cv.create_polygon(x + px(3), 0, x + px(3) + k * 0.6, 0,
                              x + k * 0.6, stick, x, stick,
                              fill=LEADER, outline="")
            x += k
        cv.create_line(px(5), stick + px(10), w - px(5), stick + px(10),
                       fill=AMBER, width=max(1, px(2)))
        return cv

    def _show_keys(self):
        """Tastatur und Maus auf einen Blick, statt drei Zeilen Kleingedrucktes.
        Keyboard and mouse at a glance instead of three lines of small print."""
        old = getattr(self, "_keys_win", None)
        if old is not None and old.winfo_exists():
            old.lift()
            return
        win = tk.Toplevel(self)
        self._keys_win = win
        win.title(t("keys_t"))
        win.configure(bg=PANEL)
        win.transient(self)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=(px(18), px(14), px(18), px(14)))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=t("keys_t"), style="Step.TLabel").pack(anchor="w")
        grid = ttk.Frame(body)
        grid.pack(fill="x", pady=(px(10), 0))
        for r, line in enumerate(t("keys_hint").split("\n")):
            key, _tab, what = line.partition("\t")
            ttk.Label(grid, text=key, style="Field.TLabel",
                      font=(FONT_SB, 10)).grid(row=r, column=0, sticky="w",
                                                padx=(0, px(18)), pady=px(2))
            ttk.Label(grid, text=what).grid(row=r, column=1, sticky="w",
                                            pady=px(2))
        for key in ("mouse_hint", "caption_hint", "tracks_hint"):
            ttk.Label(body, text=t(key), style="Dim.TLabel",
                      wraplength=px(440), justify="left").pack(
                anchor="w", pady=(px(10), 0))
        act = ttk.Frame(body)
        act.pack(fill="x", pady=(px(14), 0))
        ttk.Button(act, text=t("keys_close"), style="Accent.TButton",
                   command=win.destroy).pack(side="right")
        ttk.Button(act, text=t("keys_guide"), style="Ghost.TButton",
                   command=lambda: webbrowser.open(HELP_URL)).pack(side="right",
                                                                  padx=(0, px(8)))
        win.bind("<Escape>", lambda e: win.destroy())
        win.focus_set()

    GUIDE_STEPS = 6

    def _show_guide(self):
        """Schritt fuer Schritt zur fertigen DisDubs-Szene, vor allem die
        Namensregeln, nach denen DisDubs die Rollen verteilt.
        Step by step to a finished DisDubs scene, above all the naming rules
        DisDubs casts parts by."""
        old = getattr(self, "_guide_win", None)
        if old is not None and old.winfo_exists():
            old.lift()
            old.focus_set()
            return
        win = tk.Toplevel(self)
        self._guide_win = win
        win.title(t("guide_t"))
        win.configure(bg=PAGE)
        win.transient(self)
        h = min(px(760), max(px(360), self.winfo_screenheight() - px(120)))
        win.geometry("%dx%d" % (px(620), h))
        win.minsize(px(440), px(320))

        act = ttk.Frame(win, style="Page.TFrame",
                        padding=(px(16), px(10), px(16), px(14)))
        act.pack(side="bottom", fill="x")
        ttk.Button(act, text=t("keys_close"), style="Accent.TButton",
                   command=win.destroy).pack(side="right")
        ttk.Button(act, text=t("guide_keys"), style="PageGhost.TButton",
                   command=self._show_keys).pack(side="right", padx=(0, px(8)))

        host = ttk.Frame(win, style="Page.TFrame")
        host.pack(fill="both", expand=True)
        cv = tk.Canvas(host, bg=PAGE, highlightthickness=0, takefocus=0,
                       yscrollincrement=px(20))
        bar = ttk.Scrollbar(host, orient="vertical", command=cv.yview,
                            style="Page.Vertical.TScrollbar")
        bar.pack(side="right", fill="y", padx=(0, px(2)), pady=px(2))
        cv.pack(side="left", fill="both", expand=True)
        cv.configure(yscrollcommand=bar.set)
        body = ttk.Frame(cv, style="Page.TFrame",
                         padding=(px(16), px(14), px(12), px(4)))
        item = cv.create_window((0, 0), window=body, anchor="nw")
        labels = []

        def geom(_e=None):
            w = max(1, cv.winfo_width())
            cv.itemconfigure(item, width=w)
            # Textbreite mitziehen: Rand der Seite + Karte + Aufzaehlung
            # wrap with the window: page + card padding + bullet column
            for lbl, inset in labels:
                lbl.configure(wraplength=max(px(200), w - inset))
            cv.configure(scrollregion=(0, 0, w, body.winfo_reqheight()))
        cv.bind("<Configure>", geom)
        body.bind("<Configure>", geom)

        def wheel(e):
            cv.yview_scroll(-1 if getattr(e, "delta", 0) > 0 else 1, "units")
        win.bind("<MouseWheel>", wheel)

        head = ttk.Frame(body, style="Page.TFrame")
        head.pack(fill="x", pady=(0, px(8)))
        self._mark(head).pack(side="left", padx=(0, px(10)))
        ttk.Label(head, text=t("guide_t"), style="Head.TLabel").pack(side="left")
        intro = ttk.Label(body, text=t("guide_intro"), style="Page.TLabel",
                          justify="left")
        intro.pack(anchor="w", fill="x", pady=(0, px(12)))
        labels.append((intro, px(40)))

        card_in = px(16 + 12 + 32 + 4)           # Seite + Karte / page + card
        for n in range(1, self.GUIDE_STEPS + 1):
            step, _head = self._card(body, n, t("guide_%dt" % n))
            for line in t("guide_%d" % n).split("\n"):
                if line.startswith("• "):
                    row = ttk.Frame(step)
                    row.pack(fill="x", pady=(px(3), 0))
                    ttk.Label(row, text="•", foreground=AMBER).pack(
                        side="left", anchor="n", padx=(px(2), px(8)))
                    lbl = ttk.Label(row, text=line[2:], justify="left")
                    lbl.pack(side="left", fill="x", expand=True)
                    labels.append((lbl, card_in + px(20)))
                else:
                    lbl = ttk.Label(step, text=line, justify="left")
                    lbl.pack(anchor="w", fill="x", pady=(0, px(2)))
                    labels.append((lbl, card_in))

        win.bind("<Escape>", lambda e: win.destroy())
        win.focus_set()

    def _swatch(self, col):
        """Kleines Farbquadrat je Sprecher fuer die Liste / speaker swatch."""
        cache = self.__dict__.setdefault("_swatches", {})
        if col not in cache:
            n = px(10)
            img = tk.PhotoImage(width=n + px(6), height=n)
            img.put(col, to=(0, 0, n, n))
            cache[col] = img
        return cache[col]

    def _build_ui(self):
        self.title(t("title"))

        # Der Inhalt liegt in einem Canvas mit Scrollbalken: passt er nicht
        # ins Fenster, scrollt die Seite statt unten abgeschnitten zu werden.
        # The content sits in a scrolling canvas: too small a window scrolls
        # instead of cutting off the bottom.
        outer = ttk.Frame(self, style="Page.TFrame")
        outer.pack(fill="both", expand=True)
        self.ui_root = outer

        # Update-Banner ausserhalb des Scrollbereichs / banner outside scroll
        self.banner = ttk.Frame(outer, style="Ban.TFrame")
        self.upd_text = None
        self.upd_status = None

        host = ttk.Frame(outer, style="Page.TFrame")
        host.pack(fill="both", expand=True)
        self.scroll_host = host
        self.vcanvas = tk.Canvas(host, bg=PAGE, highlightthickness=0, takefocus=0,
                                 yscrollincrement=px(20))
        self.vcanvas.pack(side="left", fill="both", expand=True)
        vbar = ttk.Scrollbar(host, orient="vertical", command=self.vcanvas.yview,
                             style="Page.Vertical.TScrollbar")
        vbar.pack(side="right", fill="y", padx=(0, px(2)), pady=px(2))
        self.vcanvas.configure(yscrollcommand=vbar.set)

        root = ttk.Frame(self.vcanvas, style="Page.TFrame",
                         padding=(px(16), px(12), px(16), px(12)))
        self._root_win = self.vcanvas.create_window((0, 0), window=root,
                                                    anchor="nw")
        self.root_frame = root
        root.bind("<Configure>", self._scroll_geom)
        self.vcanvas.bind("<Configure>", self._scroll_geom)

        # ---------------- Kopfzeile / header
        top = ttk.Frame(root, style="Page.TFrame")
        top.pack(fill="x", pady=(0, px(12)))
        self._mark(top).pack(side="left", padx=(0, px(10)))
        ttk.Label(top, text="DubForge", style="Head.TLabel").pack(side="left")
        ttk.Label(top, text=t("tagline"), style="Tag.TLabel").pack(
            side="left", padx=(px(12), 0), pady=(px(5), 0))
        self.lang_box = ttk.Combobox(top, textvariable=self.lang_var, width=9,
                                     state="readonly",
                                     values=("Deutsch", "English"))
        self.lang_box.pack(side="right")
        self.lang_box.bind("<<ComboboxSelected>>", self._change_lang)
        ttk.Label(top, text=t("lang_label"),
                  style="PageDim.TLabel").pack(side="right", padx=(0, px(8)))
        ttk.Button(top, text=t("help"), style="PageGhost.TButton",
                   command=self._show_keys).pack(side="right", padx=(0, px(16)))
        ttk.Button(top, text=t("guide_btn"), style="PageGhost.TButton",
                   command=self._show_guide).pack(side="right", padx=(0, px(4)))
        self.updchk_btn = ttk.Button(top, text=t("upd_check_btn"),
                                     style="PageGhost.TButton",
                                     command=self.check_updates_now)
        self.updchk_btn.pack(side="right", padx=(0, px(4)))
        # Warnzeile fuer fehlende Werkzeuge / warning row for missing tools
        self.warn_lbl = ttk.Label(root, text="", style="Warn.TLabel")

        # ---------------- Schritt 1: Quelle / source
        step1, _h1 = self._card(root, 1, t("s1"))

        r1 = ttk.Frame(step1)
        r1.pack(fill="x")
        seg = ttk.Frame(r1, style="Page.TFrame", padding=px(2))
        seg.pack(side="left", padx=(0, px(10)))
        for val, key in (("url", "src_url"), ("file", "src_file")):
            ttk.Radiobutton(seg, text=t(key), value=val, variable=self.src_mode,
                            style="Seg.TRadiobutton",
                            command=self._sync_src).pack(side="left")
        self.url_entry = ttk.Entry(r1, textvariable=self.url_var)
        self.url_entry.pack(side="left", fill="x", expand=True)
        self.file_btn = ttk.Button(r1, text=t("pick_file"), command=self._pick_file)
        self.file_btn.pack(side="left", padx=(px(8), 0))
        ttk.Button(r1, text=t("open_pack"),
                   command=self.open_pack).pack(side="left", padx=(px(8), 0))

        r2 = ttk.Frame(step1)
        r2.pack(fill="x", pady=(px(10), 0))
        ttk.Label(r2, text=t("from"), style="Field.TLabel").pack(side="left")
        ttk.Entry(r2, textvariable=self.t_start, width=10,
                  font=(MONO, 10)).pack(side="left", padx=(px(6), px(12)))
        ttk.Label(r2, text=t("to"), style="Field.TLabel").pack(side="left")
        ttk.Entry(r2, textvariable=self.t_end, width=10,
                  font=(MONO, 10)).pack(side="left", padx=(px(6), px(10)))
        ttk.Label(r2, text=t("time_hint"),
                  style="Dim.TLabel").pack(side="left", padx=(0, px(18)))
        self.sep_chk = ttk.Checkbutton(r2, text=t("sep_voc"),
                                       variable=self.sep_var)
        self.sep_chk.pack(side="left")

        r3 = ttk.Frame(step1)
        r3.pack(fill="x", pady=(px(12), 0))
        self.analyze_btn = ttk.Button(r3, text=t("analyze"),
                                      style="Accent.TButton",
                                      command=self.start_analyze)
        self.analyze_btn.pack(side="left")
        ttk.Label(r3, text=t("demucs_hint"), style="Dim.TLabel").pack(
            side="left", padx=(px(12), 0))
        self.upd_btn = ttk.Button(r3, text=t("upd_ytdlp"), style="Ghost.TButton",
                                  command=self.update_ytdlp)
        self.upd_btn.pack(side="right")

        # ---------------- Schritt 2: Clips und Spuren / clips and tracks
        step2, h2 = self._card(root, 2, t("s2"), expand=True)
        self.stats_lbl = ttk.Label(h2, text="", style="Stats.TLabel")
        self.stats_lbl.pack(side="right", pady=(px(3), 0))
        self.cast_lbl = ttk.Label(h2, text="", style="Cast.TLabel")

        bar = ttk.Frame(step2)
        bar.pack(fill="x")
        self.play_btn = ttk.Button(bar, text="▶  " + t("btn_play"),
                                   command=self._play_selected)
        self.play_btn.pack(side="left")
        ttk.Button(bar, text="■", style="Tool.TButton", width=2,
                   command=self._stop_play).pack(side="left", padx=(px(2), px(8)))
        self.pad_chk = ttk.Checkbutton(bar, text=t("play_pad"),
                                       variable=self.play_pad, takefocus=False,
                                       command=self._play_pad_changed)
        self.pad_chk.pack(side="left", padx=(0, px(14)))
        zoom = ttk.Frame(bar)
        zoom.pack(side="left")
        for key, cmd in (("zoom_out", lambda: self._zoom(1.7)),
                         ("zoom_in", lambda: self._zoom(0.6)),
                         ("zoom_all", self._zoom_all),
                         ("zoom_sel", self._zoom_selected)):
            ttk.Button(zoom, text=t(key), style="Ghost.TButton",
                       command=cmd).pack(side="left")
        self.subs_mb = ttk.Menubutton(bar, text=t("subs_menu"))
        sm = self._menu(self.subs_mb)
        sm.add_command(label=t("subs_file"), command=self.import_subs_file)
        sm.add_command(label=t("subs_yt", self._sub_lang_label()),
                       command=self.fetch_subs_youtube)
        sm.add_command(label=t("subs_asr"), command=self.transcribe_dialog)
        sm.add_separator()
        sm.add_command(label=t("subs_clear"), command=self.clear_captions)
        self.subs_mb.configure(menu=sm)
        self.subs_mb.pack(side="right")

        self.det_mb = ttk.Menubutton(bar, text=t("detect_menu"))
        dm = self._menu(self.det_mb)
        dm.add_command(label=t("redetect"), command=self.redetect)
        dm.add_command(label=t("sep_now"), command=self.separate_now)
        dm.add_separator()
        sub1 = self._menu(dm)
        for key, val in (("sens_low", 0.6), ("sens_norm", 1.0),
                         ("sens_high", 1.5), ("sens_vhigh", 2.2)):
            sub1.add_radiobutton(label=t(key), variable=self.sens, value=val,
                                 command=self._detect_setting_changed)
        dm.add_cascade(label=t("sensitivity"), menu=sub1)
        sub2 = self._menu(dm)
        for val in (3.0, 4.0, 6.0, 8.0, 12.0, 20.0):
            sub2.add_radiobutton(label="%g s" % val, variable=self.maxlen, value=val,
                                 command=self._detect_setting_changed)
        dm.add_cascade(label=t("maxlen"), menu=sub2)
        self.det_mb.configure(menu=dm)
        self.det_mb.pack(side="right", padx=(0, px(6)))
        ttk.Button(bar, text=t("add_track"),
                   command=self.add_track).pack(side="right", padx=(0, px(6)))
        self.redo_btn = ttk.Button(bar, text="↷", width=2, style="Tool.TButton",
                                   command=self.redo)
        self.redo_btn.pack(side="right", padx=(0, px(14)))
        self.undo_btn = ttk.Button(bar, text="↶", width=2, style="Tool.TButton",
                                   command=self.undo)
        self.undo_btn.pack(side="right", padx=(0, px(2)))

        # Zeitleiste: der Rahmen zeigt, ob sie die Tastatur hat.
        # Timeline: its frame shows whether it has the keyboard.
        self.canvas = tk.Canvas(step2, height=RULER_H + WAVE_H + LANE_H + ADD_H,
                                bg=FIELD, highlightthickness=1,
                                highlightbackground=LINE_SOFT,
                                highlightcolor=AMBER_DEEP)
        self.canvas.pack(fill="x", pady=(px(10), 0))
        self.canvas.bind("<Configure>", lambda e: self.draw_wave())
        self.canvas.bind("<ButtonPress-1>", self._canvas_down)
        self.canvas.bind("<B1-Motion>", self._canvas_move)
        self.canvas.bind("<ButtonRelease-1>", self._canvas_up)
        self.canvas.bind("<Motion>", self._canvas_hover)
        self.canvas.bind("<MouseWheel>", self._canvas_wheel)
        self.canvas.bind("<Shift-MouseWheel>", self._canvas_wheel)
        self.canvas.bind("<Control-MouseWheel>", self._canvas_wheel)
        self.canvas.bind("<Double-Button-1>", self._canvas_double)
        self.canvas.bind("<Button-3>", self._canvas_right)

        # Der Regler verschiebt den sichtbaren Ausschnitt - er gehoert unter
        # die Zeitleiste wie ein Scrollbalken. / pans the view, so it sits
        # under the timeline like a scrollbar.
        self.hscroll = ttk.Scale(step2, from_=0.0, to=1.0, orient="horizontal",
                                 command=self._scroll_to)
        self.hscroll.pack(fill="x", pady=(px(4), 0), padx=(GUTTER, 0))
        hint = ttk.Frame(step2)
        hint.pack(fill="x", pady=(px(5), 0))
        ttk.Label(hint, text=t("mouse_hint"), style="Dim.TLabel").pack(side="left")

        # ---- Clip-Streifen: Bild links, Felder rechts / clip strip
        strip = ttk.Frame(step2)
        strip.pack(fill="x", pady=(px(12), 0))
        self.preview = tk.Canvas(strip, width=px(224), height=px(126), bg=FIELD,
                                 highlightthickness=0)
        self.preview.pack(side="left", anchor="n")
        self._preview_placeholder("preview_none")
        fields = ttk.Frame(strip, padding=(px(16), 0, 0, 0))
        fields.pack(side="left", fill="both", expand=True)

        f1 = ttk.Frame(fields)
        f1.pack(fill="x")
        self.insp_title = ttk.Label(f1, text=t("insp_none"), style="Insp.TLabel")
        self.insp_title.pack(side="left")
        ttk.Label(f1, text=t("insp_track"), style="Field.TLabel").pack(
            side="left", padx=(px(8), px(6)))
        self.track_box = ttk.Combobox(f1, textvariable=self.track_var, width=16,
                                      state="readonly")
        self.track_box.pack(side="left")
        self.track_box.bind("<<ComboboxSelected>>", self._insp_track_changed)
        ttk.Label(f1, text=t("insp_start"), style="Field.TLabel").pack(
            side="left", padx=(px(16), px(6)))
        e1 = ttk.Entry(f1, textvariable=self.start_var, width=9, font=(MONO, 10))
        e1.pack(side="left")
        e1.bind("<Return>", lambda e: self._insp_time_apply())
        e1.bind("<FocusOut>", lambda e: self._insp_time_apply())
        ttk.Label(f1, text=t("insp_end"), style="Field.TLabel").pack(
            side="left", padx=(px(10), px(6)))
        e2 = ttk.Entry(f1, textvariable=self.end_var, width=9, font=(MONO, 10))
        e2.pack(side="left")
        e2.bind("<Return>", lambda e: self._insp_time_apply())
        e2.bind("<FocusOut>", lambda e: self._insp_time_apply())

        # Der Untertitel ist das Feld, in dem man am meisten tippt: gross.
        # The subtitle is where most of the typing happens: give it room.
        f2 = ttk.Frame(fields)
        f2.pack(fill="x", pady=(px(12), 0))
        ttk.Label(f2, text=t("caption"), style="Field.TLabel").pack(side="left")
        self.caption_entry = ttk.Entry(f2, textvariable=self.caption_var,
                                       font=(FONT, 12))
        self.caption_entry.pack(side="left", fill="x", expand=True,
                                padx=(px(8), 0), ipady=px(3))
        self.caption_entry.bind("<Return>", self._caption_next)
        self.caption_entry.bind("<FocusOut>", lambda e: self._caption_save())
        self.caption_entry.bind("<Escape>", lambda e: self.canvas.focus_set())
        self.caption_entry.bind("<space>", self._caption_space)
        self.caption_entry.bind("<Control-space>",
                                lambda e: (self._play_selected(), "break")[1])
        f3 = ttk.Frame(fields)
        f3.pack(fill="x", pady=(px(6), 0))
        ttk.Label(f3, text=t("caption_hint"), style="Dim.TLabel").pack(side="left")
        f4 = ttk.Frame(fields)
        f4.pack(fill="x", pady=(px(8), 0))
        for key, cmd in (("btn_split", self._split_selected),
                         ("btn_dup", self._duplicate_selected),
                         ("btn_delete", self._delete_selected)):
            ttk.Button(f4, text=t(key), command=cmd).pack(side="left",
                                                          padx=(0, px(6)))

        # ---- Liste / list: Farbquadrat je Sprecher, Schrift bleibt lesbar
        mid = ttk.Frame(step2)
        mid.pack(fill="both", expand=True, pady=(px(12), 0))
        cols = ("track", "start", "end", "len", "caption")
        self.tree = ttk.Treeview(mid, columns=cols, show="tree headings",
                                 height=4)
        self.tree.heading("#0", text=t("col_nr"), anchor="w")
        self.tree.column("#0", width=px(64), minwidth=px(64), stretch=False,
                         anchor="w")
        for c, key, w in (("track", "col_track", 140), ("start", "col_start", 84),
                          ("end", "col_end", 84), ("len", "col_len", 70),
                          ("caption", "col_caption", 320)):
            self.tree.heading(c, text=t(key),
                              anchor="w" if c in ("track", "caption") else "center")
            self.tree.column(c, width=px(w), minwidth=px(w),
                             anchor="w" if c in ("track", "caption") else "center",
                             stretch=(c == "caption"))
        self.tree.tag_configure("odd", background="#141518")
        self.tree.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        sb.pack(side="left", fill="y", padx=(px(3), 0))
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", self._tree_select)
        self.tree.bind("<Double-Button-1>", lambda e: self._focus_caption())

        # ---------------- Schritt 3: Bauen / build
        step3, _h3 = self._card(root, 3, t("s3"))

        g = ttk.Frame(step3)
        g.pack(fill="x")
        ttk.Label(g, text=t("pack_name"), style="Field.TLabel").pack(side="left")
        ttk.Entry(g, textvariable=self.pack_name, width=28).pack(
            side="left", padx=(px(6), px(14)))
        ttk.Label(g, text=t("author"), style="Field.TLabel").pack(side="left")
        ttk.Entry(g, textvariable=self.author, width=20).pack(
            side="left", padx=(px(6), px(14)))
        ttk.Checkbutton(g, text=t("is_dub"), variable=self.is_dub).pack(
            side="left")
        ttk.Combobox(g, textvariable=self.vheight, width=6, state="readonly",
                     values=("1080", "720", "540", "480", "360")).pack(side="right")
        ttk.Label(g, text=t("vheight"), style="Field.TLabel").pack(
            side="right", padx=(px(10), px(6)))

        act = ttk.Frame(step3)
        act.pack(fill="x", pady=(px(14), 0))
        # Fuer DisDubs ist das ZIP das Ergebnis - es baut bei Bedarf selbst.
        # For DisDubs the zip is the deliverable - it builds first if needed.
        self.zip_btn = ttk.Button(act, text=t("zip"), style="Accent.TButton",
                                  command=self.zip_pack)
        self.zip_btn.pack(side="left")
        self.build_btn = ttk.Button(act, text=t("build"), command=self.start_build)
        self.build_btn.pack(side="left", padx=(px(8), 0))
        ttk.Button(act, text=t("open_out"), style="Ghost.TButton",
                   command=self._open_out).pack(side="left", padx=(px(8), 0))
        self.install_btn = ttk.Button(act, text=t("install"), command=self.install)
        self.install_btn.pack(side="right")
        ttk.Button(act, text=t("browse"), style="Ghost.TButton",
                   command=self._pick_target).pack(side="right", padx=(px(4), px(8)))
        ttk.Entry(act, textvariable=self.target_dir).pack(
            side="right", fill="x", expand=True, padx=(px(6), 0))
        ttk.Label(act, text=t("target_dir"), style="Field.TLabel").pack(
            side="right", padx=(px(40), 0))

        # ---------------- Fortschritt und Protokoll / progress and log
        foot_card = ttk.Frame(root, style="Card.TFrame",
                              padding=(px(16), px(9), px(16), px(9)))
        foot_card.pack(fill="x")
        foot = ttk.Frame(foot_card)
        foot.pack(fill="x")
        self.status = ttk.Label(foot, text=t("ready"), style="Status.TLabel")
        self.status.pack(side="left", fill="x", expand=True)
        self.log_btn = ttk.Button(foot, text="", style="Ghost.TButton",
                                  command=self._toggle_log)
        self.log_btn.pack(side="right", padx=(px(6), 0))
        self.cancel_btn = ttk.Button(foot, text=t("cancel"), style="Ghost.TButton",
                                     command=self.cancel_job, state="disabled")
        self.cancel_btn.pack(side="right", padx=(px(6), 0))
        self.prog = ttk.Progressbar(foot, mode="determinate", maximum=100,
                                    length=px(240))
        self.prog.pack(side="right", pady=(px(2), 0))
        self.built_lbl = ttk.Label(foot, text="", style="Built.TLabel")
        self.built_lbl.pack(side="right", padx=(0, px(14)))
        self._url_span_guard()

        self.logf = ttk.Frame(foot_card)
        self.log = tk.Text(self.logf, height=6, bg=FIELD, fg="#8b929c",
                           insertbackground=INK, relief="flat", bd=0,
                           padx=px(10), pady=px(8), highlightthickness=0,
                           selectbackground=AMBER_DEEP, font=(MONO, 9),
                           wrap="none")
        self.log.pack(side="left", fill="both", expand=True)
        lsb = ttk.Scrollbar(self.logf, orient="vertical", command=self.log.yview)
        lsb.pack(side="left", fill="y", padx=(px(3), 0))
        self.log.configure(yscrollcommand=lsb.set)
        self._apply_log_state()

        self._apply_tool_state()
        self._sync_src()
        self._refresh_track_box()
        self._update_undo_buttons()
        self.after_idle(self._scroll_geom)
        if self.upd_info:
            self._show_banner()

    # ------------------------------------------------------------- Scrollen
    def _scroll_geom(self, _e=None):
        """Inhaltsbreite ans Fenster koppeln, Hoehe mitwachsen lassen."""
        try:
            c, f = self.vcanvas, self.root_frame
            w = max(1, c.winfo_width())
            h = max(c.winfo_height(), f.winfo_reqheight())
            c.itemconfigure(self._root_win, width=w, height=h)
            c.configure(scrollregion=(0, 0, w, h))
        except Exception:
            pass

    def _wheel(self, event):
        """Mausrad scrollt die Seite - ausser das Widget scrollt selbst."""
        num = getattr(event, "num", 0)
        if num == 4:
            step = -1
        elif num == 5:
            step = 1
        else:
            step = -1 if getattr(event, "delta", 0) > 0 else 1

        w = event.widget
        for _ in range(30):
            if w is None or w is self:
                break
            if w is getattr(self, "canvas", None):
                return                           # Zeitleiste scrollt/zoomt selbst
            try:
                if w.winfo_class() in ("TSpinbox", "Spinbox", "TCombobox",
                                       "TScale"):
                    return
            except Exception:
                pass
            if w in (getattr(self, "tree", None), getattr(self, "log", None),
                     getattr(self, "upd_text", None)) and w is not None:
                first, last = w.yview()
                if (step < 0 and first > 0.0) or (step > 0 and last < 1.0):
                    return                       # hat noch Weg / still room
                break
            try:
                parent = w.winfo_parent()
                w = self.nametowidget(parent) if parent else None
            except Exception:
                break
        try:
            self.vcanvas.yview_scroll(step * 3, "units")
        except Exception:
            pass

    # ---------------------------------------------------------- Update
    def _check_update(self):
        """Beim Start nachsehen, ob es etwas Neues gibt / check on start."""
        cache = self.cfg.get("upd_cache") or {}
        if cache.get("tag") and upd.is_newer(cache["tag"]):
            self.upd_info = cache
            self._show_banner()
        if not upd.due(self.cfg):
            return

        def work():
            try:
                info = upd.check_latest()
            except Exception:
                return                      # kein Netz, kein Drama
            self.msgq.put(("update", info))
        threading.Thread(target=work, daemon=True).start()

    def check_updates_now(self):
        """Von Hand nachsehen - unabhaengig davon, wann zuletzt gefragt wurde.
        Check by hand, whenever the last automatic check was."""
        if getattr(self, "_upd_checking", False):
            return
        self._upd_checking = True
        try:
            self.updchk_btn.configure(state="disabled")
        except Exception:
            pass
        self.status.configure(text=t("upd_checking"))

        def work():
            try:
                self.msgq.put(("update_manual", upd.check_latest()))
            except Exception as e:
                self.msgq.put(("update_manual", {"error": str(e)}))
        threading.Thread(target=work, daemon=True).start()

    def _on_manual_check(self, info):
        self._upd_checking = False
        try:
            self.updchk_btn.configure(state="normal")
        except Exception:
            pass
        if not self.busy:
            self.status.configure(text=t("ready"))
        if info.get("error"):
            messagebox.showwarning(t("upd_check_btn"), t("upd_unreach", info["error"]))
            return
        upd.note_checked(self.cfg)
        self.cfg["upd_cache"] = info
        save_cfg(self.cfg)
        if info.get("newer"):
            self.upd_dismissed = False
            self.upd_info = info
            self._show_banner()
            self.vcanvas.yview_moveto(0)
        else:
            messagebox.showinfo(t("upd_latest_t"), t("upd_latest", upd.VERSION))

    def _show_banner(self):
        info = self.upd_info
        b = getattr(self, "banner", None)
        if b is None:
            return
        for c in b.winfo_children():
            c.destroy()
        self.upd_text = None
        self.upd_status = None
        if not info or self.upd_dismissed:
            b.pack_forget()
            return

        head = ttk.Frame(b, style="Ban.TFrame", padding=(12, 8))
        head.pack(fill="x")
        ttk.Label(head, text=t("upd_head", info.get("version", "?")),
                  style="BanHead.TLabel").pack(side="left")
        ttk.Label(head, text="    " + t("upd_sub", upd.VERSION),
                  style="BanDim.TLabel").pack(side="left")
        ttk.Button(head, text=t("upd_later"), style="Ban.TButton",
                   command=self._hide_banner).pack(side="right", padx=(6, 0))
        ttk.Button(head, text=t("upd_page"), style="Ban.TButton",
                   command=lambda: webbrowser.open(
                       info.get("page") or upd.RELEASES_PAGE)
                   ).pack(side="right", padx=6)
        self.upd_go = ttk.Button(head, text=t("upd_now"), style="Go.TButton",
                                 command=self._do_update)
        self.upd_go.pack(side="right", padx=6)
        ttk.Button(head, text=t("upd_less") if self.upd_open else t("upd_more"),
                   style="Ban.TButton",
                   command=self._toggle_notes).pack(side="right")

        if self.upd_open:
            body = ttk.Frame(b, style="Ban.TFrame", padding=(12, 0, 12, 10))
            body.pack(fill="x")
            txt = tk.Text(body, height=12, wrap="word", bg=BAN_TXT,
                          fg="#ded9ff", relief="flat", padx=10, pady=8,
                          highlightthickness=0, font=(FONT, 9))
            txt.insert("1.0", upd.plain_notes(info.get("notes"))
                       or t("upd_nonotes"))
            txt.configure(state="disabled")
            txt.pack(side="left", fill="both", expand=True)
            sb = ttk.Scrollbar(body, orient="vertical", command=txt.yview)
            sb.pack(side="left", fill="y")
            txt.configure(yscrollcommand=sb.set)
            self.upd_text = txt

        self.upd_status = ttk.Label(b, text="", style="BanDim.TLabel",
                                    padding=(12, 0, 12, 8))
        if self.upd_busy:
            self.upd_status.pack(fill="x")
        b.pack(side="top", fill="x", before=self.scroll_host)

    def _toggle_notes(self):
        self.upd_open = not self.upd_open
        self._show_banner()

    def _hide_banner(self):
        self.upd_dismissed = True
        self._show_banner()

    def _upd_say(self, text):
        if self.upd_status is None:
            return
        self.upd_status.configure(text=text)
        if not self.upd_status.winfo_ismapped():
            self.upd_status.pack(fill="x")

    def _do_update(self):
        info = self.upd_info
        if not info or self.upd_busy:
            return
        if not info.get("zip"):
            webbrowser.open(info.get("page") or upd.RELEASES_PAGE)
            return
        if not messagebox.askyesno(t("upd_ask_t"),
                                   t("upd_ask", info.get("tag", "?"))):
            return
        self.upd_busy = True
        try:
            self.upd_go.configure(state="disabled")
        except Exception:
            pass
        self._upd_say(t("upd_dl", info.get("tag", "?"), 0))

        def work():
            wd = tempfile.mkdtemp(prefix="dubstage_upd_")
            try:
                zp = os.path.join(wd, "release.zip")

                def prog(done, total):
                    pct = int(done * 100 / total) if total else 0
                    self.msgq.put(("upd_say",
                                   t("upd_dl", info.get("tag", "?"), pct)))
                upd.download_zip(info["zip"], zp, progress=prog)
                self.msgq.put(("upd_say", t("upd_check")))
                root = upd.stage(zp, os.path.join(wd, "neu"))
                self.msgq.put(("upd_say", t("upd_swap")))
                upd.apply(root, APP_DIR, which="DubForge",
                          tag=info.get("tag", ""))
                self.msgq.put(("upd_quit", None))
            except Exception as e:
                self.msgq.put(("upd_error", "%s" % e))
        threading.Thread(target=work, daemon=True).start()

    # -------------------------------------------------------- Sprachwechsel
    def _change_lang(self, _e=None):
        code = "en" if self.lang_var.get().startswith("English") else "de"
        if code == LANG:
            return
        set_lang(code)
        self.cfg["lang"] = code
        save_cfg(self.cfg)
        self._rebuild_ui()

    def _rebuild_ui(self):
        """Oberflaeche neu aufbauen, Protokoll und Auswahl behalten."""
        keep = self.log.get("1.0", "end-1c")
        self.ui_root.destroy()
        self._build_ui()
        if keep.strip():
            self.log.insert("end", keep + "\n")
            self.log.see("end")
        self.refresh_list()
        self.draw_wave()
        self._set_busy(self.busy)

    def _sub_lang_label(self):
        return "en, de" if LANG == "en" else "de, en"

    def _sub_langs(self):
        return ("en", "de") if LANG == "en" else ("de", "en")

    # -------------------------------------------------------------- Helfer
    def _sync_src(self):
        url = self.src_mode.get() == "url"
        self.url_entry.configure(state="normal" if url else "readonly")
        self.file_btn.configure(state="disabled" if url else "normal")

    def _pick_file(self):
        p = filedialog.askopenfilename(
            title=t("dlg_video_t"),
            filetypes=[(t("dlg_filter"), "*.mp4 *.mkv *.mov *.avi *.webm *.m4v "
                                         "*.wav *.mp3 *.ogg *.m4a *.flac"),
                       (t("dlg_allfiles"), "*.*")])
        if p:
            self.url_var.set(p)
            self.src_mode.set("file")
            self._sync_src()

    def _pick_target(self):
        p = filedialog.askdirectory(title=t("dlg_target_t"))
        if p:
            self.target_dir.set(p)

    def _open_out(self):
        os.makedirs(OUT_DIR, exist_ok=True)
        self._open_folder(OUT_DIR)

    @staticmethod
    def _open_folder(path):
        try:
            if os.name == "nt":
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception:
            pass

    def _toggle_log(self):
        self.log_open = not self.log_open
        self.cfg["log_open"] = self.log_open
        self._apply_log_state()

    def _apply_log_state(self):
        if self.log_open:
            self.logf.pack(fill="both", expand=False, pady=(4, 0))
            self.log_btn.configure(text=t("log_hide"))
        else:
            self.logf.pack_forget()
            self.log_btn.configure(text=t("log_show"))

    def _check_tools_async(self):
        """Werkzeuge im Hintergrund pruefen - der Start soll nicht haengen."""
        self._set_status(t("st_check"))

        def work():
            res = {"ffmpeg": bool(pc.find_tool("ffmpeg") and pc.find_tool("ffprobe")),
                   "ytdlp": bool(pc.ytdlp()),
                   "demucs": pc.has_demucs()}
            enc = None
            if res["ffmpeg"]:
                try:
                    enc = pc.check_encoders()
                except Exception:
                    enc = None
            ver, age = (None, None)
            if res["ytdlp"]:
                try:
                    ver, age = pc.ytdlp_version()
                except Exception:
                    pass
            self.msgq.put(("tools", (res, enc, ver, age)))
        threading.Thread(target=work, daemon=True).start()

    def _on_tools(self, res, enc, ver, age):
        self.have_ffmpeg = res["ffmpeg"]
        self.have_ytdlp = res["ytdlp"]
        self.have_demucs = res["demucs"]
        missing = [n for n, ok in (("ffmpeg", res["ffmpeg"]),
                                   ("yt-dlp", res["ytdlp"])) if not ok]
        if missing:
            self._log(t("missing", ", ".join(missing)))
        elif enc:
            self._log(t("ff_ready", t("yes") if enc[0] else t("no_caps"),
                        t("yes") if enc[1] else t("no_caps")))
        self._ytdlp_age = age
        if ver and age is not None:
            yt = pc.ytdlp() or []
            where = yt[0] if len(yt) == 1 else os.path.dirname(sys.executable)
            self._log(t("ytdlp_ver", ver, age) + "   -   " + str(where))
            if age > 60:
                self._log(t("ytdlp_old", age))
        if not self.busy:
            self.status.configure(text=t("ready"))
        self._apply_tool_state()

    def _apply_tool_state(self):
        """Warnzeile, Knoepfe und Demucs-Haken nach den gefundenen Werkzeugen."""
        missing = []
        if not self.have_ffmpeg:
            missing.append("ffmpeg")
        if not self.have_ytdlp:
            missing.append("yt-dlp")
        try:
            if missing:
                self.warn_lbl.configure(text="⚠  " + t("warn_tools", ", ".join(missing)))
                self.warn_lbl.pack(fill="x", pady=(6, 0), after=self.warn_lbl.master
                                   .winfo_children()[0])
            else:
                self.warn_lbl.pack_forget()
            if not self.busy:
                self.analyze_btn.configure(
                    state="normal" if self.have_ffmpeg else "disabled")
                self.build_btn.configure(
                    state="normal" if self.have_ffmpeg else "disabled")
            if self.have_demucs:
                self.sep_chk.configure(text=t("sep_voc"), state="normal")
            else:
                self.sep_var.set(False)
                self.sep_chk.configure(text=t("sep_voc") + "  " + t("warn_demucs"),
                                       state="disabled")
        except Exception:
            pass

    def update_ytdlp(self):
        before = pc.ytdlp_version()[0]

        def work():
            self._set_status(t("st_upd"), 30)
            ver, age = pc.update_ytdlp(log=self._log)
            self._new_ytdlp = ver
            self._ytdlp_age = age
            self._set_status(t("st_upd"), 100)

        def done():
            ver = getattr(self, "_new_ytdlp", None)
            if ver and ver != before:
                self._log(t("upd_done", ver))
                messagebox.showinfo(t("title"), t("upd_done", ver))
            elif ver:
                # Gleiche Version - fast immer eine aeltere Datei im PATH.
                self._log(t("upd_same", ver))
                messagebox.showwarning(t("title"), t("upd_same", ver))
            else:
                messagebox.showwarning(t("title"),
                                       t("ytdlp_fail", pc.console_python()))
        self._bg(work, on_done=done)

    # -------------------------------------------------- Thread-Kommunikation
    def _log(self, text):
        text = str(text)
        self.msgq.put(("log", text))
        f = self._logfile
        if f:
            try:
                f.write(text + "\n")
                f.flush()
            except Exception:
                pass

    def _set_status(self, text, pct=None):
        self.msgq.put(("status", (text, pct)))

    def _set_progress(self, frac):
        """0..1 aus einem Arbeitsschritt / from a worker step."""
        self.msgq.put(("progress", frac))

    def _tk_exception(self, exc, val, tb):
        """Unerwartete Fehler in Tk-Callbacks: loggen und zeigen statt schlucken."""
        text = "".join(traceback.format_exception(exc, val, tb))
        try:
            self._log(text)
        except Exception:
            pass
        try:
            messagebox.showerror(t("crash_t"), t("crash", str(val)[:300]))
        except Exception:
            pass

    def _pump(self):
        try:
            while True:
                kind, payload = self.msgq.get_nowait()
                try:
                    self._dispatch(kind, payload)
                except Exception:
                    # Ein kaputter Callback darf die Pumpe nicht toeten.
                    # A broken callback must not kill the pump.
                    self._log(traceback.format_exc())
        except queue.Empty:
            pass
        finally:
            self._pump_id = self.after(80, self._pump)

    def _dispatch(self, kind, payload):
        if kind == "log":
            self.log.insert("end", payload + "\n")
            self.log.see("end")
            if int(self.log.index("end-1c").split(".")[0]) > 600:
                self.log.delete("1.0", "200.0")
        elif kind == "status":
            text, pct = payload
            self.status.configure(text=text)
            self._bar(pct)
        elif kind == "progress":
            self._bar_frac(payload)
        elif kind == "done":
            self._set_busy(False)
            payload()
        elif kind == "cancelled":
            pc.reset_cancel()
            self._set_busy(False)
            self.status.configure(text=t("st_cancelled"))
            self._log(t("st_cancelled"))
            if payload:
                payload()
        elif kind == "error":
            self._set_busy(False)
            self.status.configure(text=t("dlg_err"))
            self._show_error(payload)
        elif kind == "tools":
            self._on_tools(*payload)
        elif kind == "preview":
            self._show_preview(*payload)
        elif kind == "play_start":
            self._on_play_start(*payload)
        elif kind == "update":
            upd.note_checked(self.cfg)
            self.cfg["upd_cache"] = payload
            save_cfg(self.cfg)
            if payload.get("newer") and not self.upd_dismissed:
                self.upd_info = payload
                self._show_banner()
        elif kind == "update_manual":
            self._on_manual_check(payload)
        elif kind == "upd_say":
            self._upd_say(payload)
        elif kind == "upd_quit":
            self._upd_say(t("upd_swap"))
            self.dirty = False
            self.after(700, self._on_close)
        elif kind == "upd_error":
            self.upd_busy = False
            try:
                self.upd_go.configure(state="normal")
            except Exception:
                pass
            self._upd_say("")
            messagebox.showerror(t("upd_fail_t"), t("upd_fail", payload))

    def _show_error(self, payload):
        """payload: str oder (text, 'ytdlp') fuer den Update-Vorschlag."""
        if isinstance(payload, tuple):
            text, kind = payload
            if kind == "ytdlp":
                if messagebox.askyesno(t("dlg_yt_t"), text + t("dlg_yt_upd")):
                    self.update_ytdlp()
                return
            payload = text
        messagebox.showerror(t("dlg_err"), payload)

    # ---- Fortschrittsbalken / progress bar
    def _bar(self, pct):
        """Prozent bekannt -> bestimmt; None -> unbestimmt (laeuft)."""
        try:
            if pct is None:
                if self.busy and str(self.prog.cget("mode")) != "indeterminate":
                    self.prog.configure(mode="indeterminate")
                    self.prog.start(12)
                return
            if str(self.prog.cget("mode")) == "indeterminate":
                self.prog.stop()
                self.prog.configure(mode="determinate")
            self.prog.configure(value=max(0, min(100, pct)))
        except Exception:
            pass

    def _bar_frac(self, frac):
        lo, hi = getattr(self, "_bar_span", (0, 100))
        self._bar(lo + (hi - lo) * max(0.0, min(1.0, float(frac))))

    def _phase(self, text, lo, hi):
        """Ein Arbeitsschritt, der von lo bis hi Prozent laeuft."""
        self._bar_span = (lo, hi)
        self._set_status(text, lo)

    def _set_busy(self, flag, what=""):
        self.busy = flag
        self.busy_what = what if flag else ""
        state = "disabled" if flag else "normal"
        for b in (self.analyze_btn, self.build_btn, self.install_btn,
                  self.zip_btn, self.upd_btn):
            b.configure(state=state)
        try:
            self.cancel_btn.configure(state="normal" if flag else "disabled")
        except Exception:
            pass
        if not flag:
            try:
                self.prog.stop()
                self.prog.configure(mode="determinate", value=0)
            except Exception:
                pass
            self._apply_tool_state()

    def _bg(self, fn, on_done=None, on_cancel=None, what=""):
        if self.busy:
            messagebox.showinfo(t("dlg_busy_t"), t("dlg_busy"))
            return
        self._set_busy(True, what)
        self._bar_span = (0, 100)
        pc.reset_cancel()

        def wrapper():
            try:
                fn()
                self.msgq.put(("done", on_done or (lambda: None)))
            except pc.Cancelled:
                self.msgq.put(("cancelled", on_cancel))
            except Exception as ex:
                if pc.cancelled():
                    self.msgq.put(("cancelled", on_cancel))
                    return
                self._log(traceback.format_exc())
                self.msgq.put(("error", self._friendly_error(ex)))
        threading.Thread(target=wrapper, daemon=True).start()

    def cancel_job(self):
        if not self.busy:
            return
        pc.cancel()
        self.status.configure(text=t("st_cancelled") + " ...")

    def _friendly_error(self, ex):
        """yt-dlp-Ausgaben in verstaendliche Meldungen uebersetzen."""
        text = str(ex)
        key, upd_helps = pc.classify_ytdlp_error(text)
        if key:
            msg = pc.M(key)
            age = getattr(self, "_ytdlp_age", None)
            if upd_helps:
                if age is not None:
                    msg += "\n\n" + t("ytdlp_ver", "", age).replace("yt-dlp  ", "yt-dlp ")
                return (msg, "ytdlp")
            return msg
        return text

    # ------------------------------------------------------ Undo / Redo
    def _state_json(self):
        return json.dumps({"tracks": self.tracks, "clips": self.clips})

    def _snapshot(self):
        """Vor jeder Aenderung aufrufen / call before every change."""
        self._undo.append(self._state_json())
        if len(self._undo) > 200:
            self._undo.pop(0)
        self._redo.clear()
        self.dirty = True
        self._update_undo_buttons()

    def _restore(self, blob):
        data = json.loads(blob)
        self.tracks = data["tracks"]
        self.clips = data["clips"]
        if self.selected is not None and self.selected >= len(self.clips):
            self.selected = len(self.clips) - 1 if self.clips else None
        self.dirty = True
        self._refresh_track_box()
        self.refresh_list()
        self.draw_wave()
        self._update_undo_buttons()

    def undo(self):
        if not self._undo:
            return
        self._caption_save()
        self._redo.append(self._state_json())
        self._restore(self._undo.pop())

    def redo(self):
        if not self._redo:
            return
        self._undo.append(self._state_json())
        self._restore(self._redo.pop())

    def _update_undo_buttons(self):
        try:
            self.undo_btn.configure(state="normal" if self._undo else "disabled")
            self.redo_btn.configure(state="normal" if self._redo else "disabled")
        except Exception:
            pass

    # ------------------------------------------------------------ Tastatur
    def _on_key(self, event):
        w = self.focus_get()
        if _is_text_widget(w):
            return
        ks = event.keysym
        if ks in ("space", "Return") and isinstance(w, (ttk.Button, ttk.Menubutton,
                                                        ttk.Checkbutton,
                                                        ttk.Radiobutton)):
            return      # der Knopf selbst reagiert / the button handles it
        if isinstance(w, (ttk.Treeview, ttk.Scale, ttk.Scrollbar)) and \
                ks in ("Up", "Down", "Left", "Right", "Home", "End",
                       "Prior", "Next"):
            return      # Liste und Regler steuern sich selbst / they navigate themselves
        ctrl = bool(event.state & 0x4)
        shift = bool(event.state & 0x1)
        if ctrl and ks.lower() == "z":
            self.undo()
        elif ctrl and ks.lower() == "y":
            self.redo()
        elif ctrl and ks.lower() == "d":
            self._duplicate_selected()
        elif ks == "space":
            if self._play:
                self._stop_play()
            else:
                self._play_selected()
            return "break"
        elif ks == "Delete":
            self._delete_selected()
        elif ks in ("Left", "Right"):
            step = 0.5 if ctrl else (0.01 if shift else 0.05)
            self._nudge(-step if ks == "Left" else step)
        elif ks in ("Up", "Down"):
            self._move_selected_track(-1 if ks == "Up" else 1)
        elif ks == "Return":
            self._focus_caption()
        elif ks == "s" and not ctrl:
            self._split_selected()
        elif ks == "Home":
            self.view_b = self.view_b - self.view_a
            self.view_a = 0.0
            self.draw_wave()
        elif ks == "End":
            span = self.view_b - self.view_a
            self.view_b = self.duration
            self.view_a = max(0.0, self.duration - span)
            self.draw_wave()

    def _nudge(self, dt):
        if self.selected is None:
            return
        c = self.clips[self.selected]
        length = c["end"] - c["start"]
        a = max(0.0, min(self.duration - length, c["start"] + dt))
        if abs(a - c["start"]) < 1e-9:
            return
        self._snapshot()
        c["start"], c["end"] = a, a + length
        # Reihenfolge kann sich aendern - dann voll auffrischen, sonst nur
        # die eine Zeile / full refresh only if the order changed
        order = sorted(range(len(self.clips)),
                       key=lambda i: (self.clips[i]["start"], self.clips[i]["track"]))
        if order != list(range(len(self.clips))):
            self._after_edit()
            return
        try:
            i = self.selected
            self.tree.set(str(i), "start", "%.3f" % c["start"])
            self.tree.set(str(i), "end", "%.3f" % c["end"])
        except Exception:
            pass
        self.start_var.set("%.3f" % c["start"])
        self.end_var.set("%.3f" % c["end"])
        self.draw_wave()

    # ------------------------------------------------------------ ANALYSE
    def start_analyze(self):
        src = self.url_var.get().strip()
        if not src:
            messagebox.showinfo(t("dlg_missing_t"), t("dlg_no_src"))
            return
        try:
            t0 = pc.parse_time(self.t_start.get())
            t1 = pc.parse_time(self.t_end.get())
        except ValueError as ex:
            messagebox.showerror(t("dlg_time_t"), str(ex))
            return
        if t0 is not None and t1 is not None and t1 <= t0:
            messagebox.showerror(t("dlg_time_t"), t("dlg_time_order"))
            return
        if self.clips and self.dirty:
            if not messagebox.askyesno(t("dlg_replace_t"), t("dlg_replace")):
                return
        sep = bool(self.sep_var.get()) and self.have_demucs
        span = None
        if t1 is not None:
            span = t1 - (t0 or 0.0)
        elif self.src_mode.get() == "file" and os.path.isfile(src):
            try:
                span = pc.probe_duration(src) - (t0 or 0.0)
            except Exception:
                span = None
        if sep and span and span > 240:
            if not messagebox.askyesno(t("dlg_long_t"),
                                       t("dlg_long", pc.fmt_time(span)[:-4])):
                return
        self._save_cfg()
        self._stop_play()
        mode = self.src_mode.get()
        opts = {"maxlen": float(self.maxlen.get()), "sens": float(self.sens.get())}
        self._bg(lambda: self._do_analyze(src, mode, t0, t1, sep, opts),
                 on_done=self._after_analyze, what=t("analyze"))

    def _new_session(self):
        """Frischer Arbeitsordner; die alte Sitzung bleibt bis zum Erfolg."""
        work = tempfile.mkdtemp(prefix="dubforge_")
        return {"work": work, "video_path": None, "audio_path": None,
                "vocals_path": None, "backing_path": None,
                "video_has_stream": False, "video_from_pack": False,
                "wave_data": [], "wave_sr": 8000, "duration": 0.0,
                "src_offset": 0.0, "source_url": "", "tracks": [], "clips": [],
                "meta": None}

    def _commit_session(self, sess):
        """Hauptthread: neue Sitzung uebernehmen, alte wegraeumen."""
        old = self.work
        self.work = sess["work"]
        for k in ("video_path", "audio_path", "vocals_path", "backing_path",
                  "video_has_stream", "video_from_pack", "wave_data", "wave_sr",
                  "duration", "src_offset", "source_url"):
            setattr(self, k, sess[k])
        self.clips = []
        self.tracks = sess["tracks"]
        self.clips = sess["clips"]
        self.transcript = None
        self._remap_key = None
        self._preview_cache = {}
        self._preview_key = None
        self._peak_cache = (None, None)
        self.playhead = None
        if old and old != self.work:
            shutil.rmtree(old, ignore_errors=True)

    def _do_analyze(self, src, mode, t0, t1, separate, opts):
        sess = self._new_session()
        work = sess["work"]
        try:
            sess["src_offset"] = float(t0 or 0.0)
            sess["source_url"] = src if mode == "url" else ""

            if mode == "url":
                self._phase(t("st_download"), 2, 22)
                try:
                    sess["video_path"] = pc.download_youtube(
                        src, t0, t1, work, log=self._log,
                        progress=self._set_progress)
                except pc.Cancelled:
                    raise
                except Exception:
                    age = getattr(self, "_ytdlp_age", None)
                    if age is not None and age > 30:
                        self._log(t("dl_hint", age))
                    raise
            else:
                if not os.path.isfile(src):
                    raise RuntimeError(pc.M("file_missing", src))
                self._phase(t("st_trim"), 2, 22)
                sess["video_path"] = pc.trim_local(src, t0, t1, work, log=self._log)

            self._phase(t("st_audio"), 22, 28)
            sess["audio_path"] = os.path.join(work, "audio.wav")
            pc.extract_audio(sess["video_path"], sess["audio_path"], log=self._log)
            sess["duration"] = pc.probe_duration(sess["audio_path"])
            self._log(t("log_len", sess["duration"]))
            try:
                sess["video_has_stream"] = pc.has_video_stream(sess["video_path"])
            except Exception:
                sess["video_has_stream"] = False

            cut_source = sess["audio_path"]
            if separate:
                self._phase(t("st_demucs"), 28, 78)
                self._set_status(t("st_demucs"), None)
                try:
                    voc, nov = pc.separate_vocals(sess["audio_path"], work,
                                                  log=self._log,
                                                  progress=self._set_progress)
                    sess["vocals_path"] = voc
                    sess["backing_path"] = nov
                    cut_source = voc
                    self._log(t("log_voc_ok"))
                except pc.Cancelled:
                    raise
                except Exception as ex:
                    self._log(t("log_voc_fail", str(ex).splitlines()[0][:70]))
                    self._voc_failed = True

            self._phase(t("st_wave"), 78, 88)
            sess["wave_data"], sess["wave_sr"] = pc.load_mono(cut_source)

            self._phase(t("st_detect"), 88, 98)
            found = pc.detect_clips(sess["wave_data"], sess["wave_sr"],
                                    max_clip=opts["maxlen"],
                                    sensitivity=opts["sens"])
            sess["tracks"] = [{"name": t("track_default"), "color": TRACK_COLORS[0]}]
            sess["clips"] = [{"start": a, "end": b, "track": 0, "caption": ""}
                             for (a, b) in found]
            self._log(t("log_found", len(sess["clips"])))
            self._pending_session = sess
            self._set_status(t("st_done_an"), 100)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise

    def _after_analyze(self):
        sess = getattr(self, "_pending_session", None)
        if sess is not None:
            self._pending_session = None
            self._commit_session(sess)
        self._undo.clear()
        self._redo.clear()
        self.dirty = False
        self.built_path = None
        self.built_info = None
        self._auto_detect_ok = True
        self.selected = 0 if self.clips else None
        self._refresh_track_box()
        self._zoom_all()
        self.refresh_list()
        self._update_undo_buttons()
        self._update_built_label()
        if getattr(self, "_voc_failed", False):
            self._voc_failed = False
            self.status.configure(text=t("st_voc_fail"))
        elif not self.video_has_stream and self.audio_path:
            self.status.configure(text=t("st_novideo"))

    # ------------------------------------------------ Pack weiterbearbeiten
    def open_pack(self):
        os.makedirs(OUT_DIR, exist_ok=True)
        folder = filedialog.askdirectory(title=t("dlg_pack_t"), initialdir=OUT_DIR)
        if not folder:
            return
        if self.clips and self.dirty:
            if not messagebox.askyesno(t("dlg_replace_t"), t("dlg_replace")):
                return
        try:
            info = pc.read_pack_for_edit(folder)
        except Exception as ex:
            messagebox.showerror(t("dlg_err"), str(ex))
            return
        source = None
        if not info["video"]:
            messagebox.showinfo(t("dlg_src_t"), t("dlg_src_for"))
            source = filedialog.askopenfilename(
                title=t("dlg_src_t"),
                filetypes=[(t("dlg_filter"), "*.mp4 *.mkv *.mov *.avi *.webm *.m4v "
                                             "*.wav *.mp3 *.ogg *.m4a *.flac"),
                           (t("dlg_allfiles"), "*.*")])
            if not source:
                return
        self._stop_play()
        self._bg(lambda: self._do_open_pack(folder, source),
                 on_done=self._after_open, what=t("open_pack"))

    def _do_open_pack(self, folder, source=None):
        self._phase(t("st_open"), 2, 10)
        info = pc.read_pack_for_edit(folder)      # prueft, bevor etwas passiert
        if not info["video"] and source:
            info["video"] = source
        if not info["video"]:
            raise RuntimeError(pc.M("no_pack", folder))
        sess = self._new_session()
        work = sess["work"]
        try:
            # Quelle sichern - beim Neubauen in denselben Ordner wuerde sie
            # sonst geloescht. / copy sources out first
            ext = os.path.splitext(info["video"])[1]
            sess["video_path"] = os.path.join(work, "source" + ext)
            shutil.copy2(info["video"], sess["video_path"])
            sess["video_from_pack"] = (ext.lower() == ".mp4" and not source)
            if info["backing"]:
                sess["backing_path"] = os.path.join(work, "backing.wav")
                shutil.copy2(info["backing"], sess["backing_path"])
            else:
                self._log(t("log_nobacking"))

            self._phase(t("st_audio"), 10, 50)
            sess["audio_path"] = os.path.join(work, "audio.wav")
            pc.extract_audio(sess["video_path"], sess["audio_path"], log=self._log)
            sess["duration"] = pc.probe_duration(sess["audio_path"])
            try:
                sess["video_has_stream"] = pc.has_video_stream(sess["video_path"])
            except Exception:
                sess["video_has_stream"] = False
            self._log(t("log_novoc"))

            self._phase(t("st_wave"), 50, 90)
            sess["wave_data"], sess["wave_sr"] = pc.load_mono(sess["audio_path"])

            tracks = []
            used = set()
            for i, tr in enumerate(info["tracks"]):
                col = tr.get("color")
                col = LEGACY_COLORS.get(str(col).lower(), col)
                if col not in TRACK_COLORS or col in used:
                    free = [c for c in TRACK_COLORS if c not in used]
                    col = free[0] if free else track_color(i)
                used.add(col)
                tracks.append({"name": str(tr.get("name") or t("track_new", i + 1)),
                               "color": col})
            if not tracks:
                tracks = [{"name": t("track_default"), "color": TRACK_COLORS[0]}]
            clips = []
            dur = sess["duration"]
            for c in info["clips"]:
                c["track"] = min(c["track"], len(tracks) - 1)
                c["end"] = min(c["end"], dur) if dur else c["end"]
                if c["end"] - c["start"] >= 0.05:
                    clips.append(c)
            sess["tracks"], sess["clips"] = tracks, clips
            meta = info.get("meta") or {}
            sess["meta"] = {"name": os.path.basename(folder),
                            "author": meta.get("author", ""),
                            "url": meta.get("source_url", ""),
                            "offset": float(meta.get("offset", 0.0) or 0.0),
                            "vheight": str(meta.get("vheight", "") or ""),
                            "folder": folder}
            sess["src_offset"] = sess["meta"]["offset"]
            sess["source_url"] = sess["meta"]["url"]
            self._pending_session = sess
            self._set_status(t("st_opened", len(clips), len(tracks)), 100)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise

    def _after_open(self):
        sess = getattr(self, "_pending_session", None)
        m = (sess or {}).get("meta") or {}
        self._opened_meta = m
        self.pack_name.set(m.get("name") or self.pack_name.get())
        if m.get("author"):
            self.author.set(m["author"])
        if m.get("url"):
            self._span_url = m["url"]
            self.url_var.set(m["url"])
            self.src_mode.set("url")
            self._sync_src()
        if m.get("vheight") in ("1080", "720", "540", "480", "360"):
            self.vheight.set(m["vheight"])
        self._after_analyze()
        self._auto_detect_ok = False      # geladene Clips nicht ueberschreiben
        if not self.backing_path and self.audio_path:
            if self.have_demucs:
                if messagebox.askyesno(t("dlg_sep_t"), t("dlg_sep_ask")):
                    self.separate_now()
            else:
                self._log(t("dlg_sep_missing"))

    # ------------------------------------------ Stimmen nachtraeglich trennen
    def separate_now(self):
        """Demucs auf die laufende Sitzung anwenden - z.B. nach 'Pack
        weiterbearbeiten'. Clips bleiben, die Wellenform zeigt danach die
        Stimmen. / run Demucs on the current session, keep the clips."""
        if not self.audio_path:
            messagebox.showinfo(t("dlg_first_t"), t("dlg_first"))
            return
        if not self.have_demucs:
            messagebox.showinfo(t("dlg_sep_t"), t("dlg_sep_missing"))
            return
        self._stop_play()
        audio, work = self.audio_path, self.work

        def job():
            self._phase(t("st_demucs"), 2, 90)
            self._set_status(t("st_demucs"), None)
            voc, nov = pc.separate_vocals(audio, work, log=self._log,
                                          progress=self._set_progress)
            self._phase(t("st_wave"), 90, 100)
            data, sr = pc.load_mono(voc)
            self._sep_result = (voc, nov, data, sr)

        def done():
            voc, nov, data, sr = self._sep_result
            self._sep_result = None
            self.vocals_path, self.backing_path = voc, nov
            self.wave_data, self.wave_sr = data, sr
            self._peak_cache = (None, None)
            self._log(t("log_voc_ok"))
            self.status.configure(text=t("st_sep_done"))
            self.draw_wave()
        self._bg(job, on_done=done, what=t("sep_now"))

    # ------------------------------------------------- Szene selbst kuerzen
    def cut_out_selection(self):
        """Den markierten Abschnitt herausschneiden, Rest zusammensetzen."""
        if self.sel_span:
            self._cut_scene(self.sel_span[0], self.sel_span[1], keep=False)

    def keep_selection(self):
        """Nur den markierten Abschnitt behalten."""
        if self.sel_span:
            self._cut_scene(self.sel_span[0], self.sel_span[1], keep=True)

    def cut_scene(self, at, keep_left):
        """Schneidet Bild und Ton der Sitzung auf einen Teil zusammen: alles
        vor bzw. nach `at` faellt weg. Die Clips wandern in die neue
        Zeitrechnung mit, was draussen liegt verschwindet. So setzt man sich
        nachtraeglich ein eigenes Ende, ohne neu herunterzuladen.

        Cuts the session's picture and sound down to one part: everything
        before (or after) `at` goes. The clips move into the new time base,
        whatever lies outside is dropped - a way to set your own end after
        the fact, without downloading the video again.
        """
        a = 0.0 if keep_left else float(at)
        b = float(at) if keep_left else float(self.duration)
        self._cut_scene(a, b, keep=True)

    def _cut_scene(self, a, b, keep=True):
        """Schneidet die Sitzung: entweder bleibt nur [a, b] stehen, oder
        genau [a, b] faellt heraus und die Reste werden zusammengesetzt.
        Either only [a, b] is kept, or exactly [a, b] falls out and the
        remaining parts are joined.
        """
        if not self.audio_path or self.duration <= 0:
            messagebox.showinfo(t("dlg_first_t"), t("dlg_first"))
            return
        a, b = max(0.0, float(a)), min(float(self.duration), float(b))
        span = b - a
        left = span if keep else (self.duration - span)
        gone = self.duration - left
        if left < MIN_SCENE or gone < 0.05:
            messagebox.showinfo(t("dlg_cut_t"), t("dlg_cut_short", MIN_SCENE))
            return
        if keep:
            _kept, drop = pc.cut_clips(self.clips, a, b)
        else:
            _kept, drop = pc.remove_span(self.clips, a, b)
        extra = t("dlg_cut_clips", drop) if drop else ""
        if keep:
            ask = t("dlg_cut_ask", pc.fmt_time(self.duration),
                    pc.fmt_time(left), pc.fmt_time(gone), extra)
        else:
            ask = t("dlg_out_ask", pc.fmt_time(gone), extra)
        if not messagebox.askyesno(t("dlg_cut_t"), ask):
            return
        self._stop_play()

        work = self.work
        n = self._cut_n = getattr(self, "_cut_n", 0) + 1
        src, audio = self.video_path, self.audio_path
        voc, nov, has_v = self.vocals_path, self.backing_path, self.video_has_stream

        def cut(path, out, video):
            """Behalten oder herausschneiden - und wenn die Luecke am Rand
            liegt, ist beides dasselbe."""
            if keep:
                return pc.cut_media(path, a, b, out, video=video,
                                    log=self._log, progress=self._set_progress)
            if a <= 0.02:
                return pc.cut_media(path, b, self.duration, out, video=video,
                                    log=self._log, progress=self._set_progress)
            if b >= self.duration - 0.02:
                return pc.cut_media(path, 0.0, a, out, video=video,
                                    log=self._log, progress=self._set_progress)
            return pc.cut_gap(path, a, b, out, video=video, log=self._log,
                              progress=self._set_progress)

        def job():
            self._phase(t("st_cut"), 2, 70)
            ext = ".mkv" if has_v else (os.path.splitext(src or "")[1] or ".wav")
            if not has_v and not keep:
                ext = ".wav"          # mittendrin schneiden heisst neu kodieren
            new_src = os.path.join(work, "scene%d%s" % (n, ext))
            cut(src or audio, new_src, has_v)
            self._phase(t("st_audio"), 70, 80)
            new_audio = os.path.join(work, "audio_cut%d.wav" % n)
            pc.extract_audio(new_src, new_audio, log=self._log)
            new_voc = new_nov = None
            if voc and os.path.isfile(voc):
                new_voc = os.path.join(work, "vocals_cut%d.wav" % n)
                cut(voc, new_voc, False)
            if nov and os.path.isfile(nov):
                new_nov = os.path.join(work, "backing_cut%d.wav" % n)
                cut(nov, new_nov, False)
            self._phase(t("st_wave"), 80, 98)
            data, sr = pc.load_mono(new_voc or new_audio)
            self._cut_result = (new_src, new_audio, new_voc, new_nov, data, sr,
                                pc.probe_duration(new_audio))

        def done():
            (new_src, new_audio, new_voc, new_nov,
             data, sr, dur) = self._cut_result
            self._cut_result = None
            if keep:
                clips, dropped = pc.cut_clips(self.clips, a, b)
            else:
                clips, dropped = pc.remove_span(self.clips, a, b)
            self.video_path, self.audio_path = new_src, new_audio
            # Die Zeiten des Transkripts passen nach dem Schnitt nicht mehr.
            self.transcript = None
            self.vocals_path, self.backing_path = new_voc, new_nov
            self.wave_data, self.wave_sr = data, sr
            self.duration = dur if dur > 0 else left
            if keep:
                self.src_offset = float(self.src_offset or 0.0) + a
            self.sel_span = None
            self.clips = clips
            self._peak_cache = (None, None)
            self._preview_cache = {}
            self._preview_key = None
            self.playhead = None
            self.selected = 0 if self.clips else None
            self.built_path = None
            self.built_info = None
            self.dirty = True
            # Die Dateien sind geschnitten - ein Rueckgaengig, das nur die
            # Clips zuruecksetzt, waere gelogen. / undo only holds clips and
            # would lie about the media, so the stack starts over.
            self._undo.clear()
            self._redo.clear()
            self._log(t("log_cut", pc.fmt_time(a), pc.fmt_time(b), dropped))
            self._peak_cache = (None, None)
            self._refresh_track_box()
            self._zoom_all()
            self.refresh_list()
            self._update_undo_buttons()
            self._update_built_label()
            self.draw_wave()
            self.status.configure(text=t("st_cut_done",
                                         pc.fmt_time(self.duration)))

        self._bg(job, on_done=done, what=t("dlg_cut_t"))

    # ---------------------------------------------------------- Erkennung
    def redetect(self, quiet=False):
        if not len(self.wave_data):
            if not quiet:
                messagebox.showinfo(t("dlg_first_t"), t("dlg_first"))
            return
        if not quiet and self.clips and (len(self.tracks) > 1 or
                                         any(c.get("caption") for c in self.clips)):
            if not messagebox.askyesno(t("dlg_track_t"), t("dlg_redetect")):
                return
        found = pc.detect_clips(self.wave_data, self.wave_sr,
                                max_clip=float(self.maxlen.get()),
                                sensitivity=float(self.sens.get()))
        old = list(self.clips)
        self._snapshot()
        new = []
        for a, b in found:
            best, best_ov = None, 0.0
            for c in old:
                ov = min(b, c["end"]) - max(a, c["start"])
                if ov > best_ov:
                    best, best_ov = c, ov
            # Spur und Untertitel vom Clip mit der groessten Ueberlappung
            # uebernehmen / carry track + caption from the best overlap
            new.append({"start": a, "end": b,
                        "track": best["track"] if best else 0,
                        "caption": best.get("caption", "") if best else ""})
        self.clips = new
        self.selected = 0 if self.clips else None
        self._log(t("log_redet", len(self.clips)))
        self.refresh_list()
        self.draw_wave()

    def _detect_setting_changed(self):
        """Regler im Erkennungs-Menue: solange nichts von Hand geaendert
        wurde, gleich neu erkennen. / auto re-run while nothing is edited."""
        if self._auto_detect_ok and not self.dirty and len(self.wave_data):
            self.redetect(quiet=True)
            self.dirty = False
            self._undo.clear()
            self._update_undo_buttons()

    # -------------------------------------------------------------- Spuren
    def _new_track(self, name, idx=None, color=None):
        used = {tr.get("color") for tr in self.tracks}
        if color not in TRACK_COLORS:
            color = None
        if color is None:
            if idx is not None and track_color(idx) not in used:
                color = track_color(idx)
            else:
                free = [c for c in TRACK_COLORS if c not in used]
                color = free[0] if free else track_color(len(self.tracks))
        return {"name": name, "color": color}

    def _track_tag(self, track_idx):
        col = self.tracks[track_idx]["color"] if 0 <= track_idx < len(self.tracks) \
            else TRACK_COLORS[0]
        return "t%d" % (TRACK_COLORS.index(col) if col in TRACK_COLORS else 0)

    def add_track(self, name=None):
        if not self.tracks and not len(self.wave_data):
            messagebox.showinfo(t("dlg_first_t"), t("dlg_first"))
            return None
        if name is None:
            name = simpledialog.askstring(
                t("dlg_track_t"), t("dlg_track_name"),
                initialvalue=t("track_new", len(self.tracks) + 1), parent=self)
            if not name:
                return None
        self._snapshot()
        self.tracks.append(self._new_track(name.strip()))
        self._refresh_track_box()
        self.refresh_list()
        self.draw_wave()
        return len(self.tracks) - 1

    def rename_track(self, i):
        if not (0 <= i < len(self.tracks)):
            return
        new = simpledialog.askstring(t("dlg_track_t"), t("dlg_track_name"),
                                     initialvalue=self.tracks[i]["name"],
                                     parent=self)
        if new and new.strip() and new.strip() != self.tracks[i]["name"]:
            self._snapshot()
            self.tracks[i]["name"] = new.strip()
            self._refresh_track_box()
            self.refresh_list()
            self.draw_wave()

    def recolor_track(self, i):
        used = {tr["color"] for tr in self.tracks}
        cur = TRACK_COLORS.index(self.tracks[i]["color"]) \
            if self.tracks[i]["color"] in TRACK_COLORS else -1
        for k in range(1, len(TRACK_COLORS) + 1):
            cand = track_color(cur + k)
            if cand not in used or cand == self.tracks[i]["color"]:
                self._snapshot()
                self.tracks[i]["color"] = cand
                break
        self.refresh_list()
        self.draw_wave()

    def move_track(self, i, delta):
        j = i + delta
        if not (0 <= i < len(self.tracks)) or not (0 <= j < len(self.tracks)):
            return
        self._snapshot()
        self.tracks[i], self.tracks[j] = self.tracks[j], self.tracks[i]
        for c in self.clips:
            if c["track"] == i:
                c["track"] = j
            elif c["track"] == j:
                c["track"] = i
        self._refresh_track_box()
        self.refresh_list()
        self.draw_wave()

    def delete_track(self, i):
        if len(self.tracks) <= 1 or not (0 <= i < len(self.tracks)):
            return
        n = sum(1 for c in self.clips if c["track"] == i)
        if n and not messagebox.askyesno(t("dlg_track_t"),
                                         t("dlg_track_del", self.tracks[i]["name"], n)):
            return
        self._snapshot()
        sel = self.clips[self.selected] if self.selected is not None else None
        del self.tracks[i]
        self.clips = [c for c in self.clips if c["track"] != i]
        for c in self.clips:
            if c["track"] > i:
                c["track"] -= 1
        self.selected = self._index_of(sel)
        self._refresh_track_box()
        self.refresh_list()
        self.draw_wave()

    def _refresh_track_box(self):
        try:
            self.track_box.configure(values=[tr["name"] for tr in self.tracks])
        except Exception:
            pass

    def _move_selected_track(self, delta):
        if self.selected is None:
            return
        c = self.clips[self.selected]
        j = c["track"] + delta
        if not (0 <= j < len(self.tracks)):
            return
        self._snapshot()
        c["track"] = j
        self._after_edit()

    def _insp_track_changed(self, _e=None):
        if self.selected is None:
            return
        name = self.track_var.get()
        for i, tr in enumerate(self.tracks):
            if tr["name"] == name:
                if self.clips[self.selected]["track"] != i:
                    self._snapshot()
                    self.clips[self.selected]["track"] = i
                    self._after_edit()
                break
        self.canvas.focus_set()

    # ---------------------------------------------------------- Clip-Liste
    def _index_of(self, clip):
        if clip is None:
            return None
        for i, c in enumerate(self.clips):
            if c is clip:
                return i
        return None

    def _normalize(self):
        """Sortiert die Clips nach Start und haelt die Auswahl fest."""
        sel = self.clips[self.selected] if self.selected is not None and \
            0 <= self.selected < len(self.clips) else None
        self.clips.sort(key=lambda c: (c["start"], c["track"]))
        self.selected = self._index_of(sel)

    def _after_edit(self):
        self._normalize()
        self.refresh_list()
        self.draw_wave()

    def refresh_list(self):
        self._normalize()
        self._remap_captions()
        self.tree.delete(*self.tree.get_children())
        for i, c in enumerate(self.clips):
            tr = self.tracks[c["track"]] if 0 <= c["track"] < len(self.tracks) \
                else {"name": "?"}
            col = self.tracks[c["track"]]["color"] \
                if 0 <= c["track"] < len(self.tracks) else INK_FAINT
            self.tree.insert("", "end", iid=str(i), text=" %d" % (i + 1),
                             image=self._swatch(col), values=(
                tr["name"], "%.3f" % c["start"], "%.3f" % c["end"],
                "%.2f" % (c["end"] - c["start"]), c.get("caption", "")),
                tags=("odd",) if i % 2 else ())
        if self.selected is not None and 0 <= self.selected < len(self.clips):
            self._syncing = True
            try:
                self.tree.selection_set(str(self.selected))
                self.tree.see(str(self.selected))
            finally:
                self._syncing = False
        else:
            self.tree.selection_remove(self.tree.selection())
        self._load_inspector()
        self._update_stats()

    def _update_stats(self):
        if not self.clips:
            self.stats_lbl.configure(text="")
            return
        spoken = sum(c["end"] - c["start"] for c in self.clips)
        nocap = sum(1 for c in self.clips if not c.get("caption"))
        txt = t("stats", len(self.clips), len(self.tracks), nocap,
                pc.fmt_time(spoken)[:-2])
        ov = 0
        by = {}
        for c in self.clips:
            by.setdefault(c["track"], []).append(c)
        for lst in by.values():
            lst.sort(key=lambda c: c["start"])
            for a, b in zip(lst, lst[1:]):
                if b["start"] < a["end"] - 1e-6:
                    ov += 1
        if ov:
            txt += ", " + t("overlap_note", ov)
        parts = pc.disdubs_parts(self.tracks, self.clips)
        if len(self.tracks) > 1:
            txt += "     " + t("stats_parts", parts)
        self.stats_lbl.configure(text=txt)
        # Mehrere Spuren, aber DisDubs wuerde alles als EINE Rolle besetzen:
        # dann - und nur dann - den Hinweis zum Benennen zeigen.
        # Several tracks but DisDubs would cast one part: only then show how
        # to name them.
        try:
            if len(self.tracks) > 1 and parts <= 1:
                self.cast_lbl.configure(text="\u26a0  " + t("tracks_hint"))
                self.cast_lbl.pack(side="left", padx=(px(14), 0))
            else:
                self.cast_lbl.pack_forget()
        except Exception:
            pass

    def _tree_select(self, _e=None):
        if self._syncing:
            return
        sel = self.tree.selection()
        if sel:
            self._caption_save()
            self.selected = int(sel[0])
            self._load_inspector()
            self.draw_wave()

    # ------------------------------------------------------------ Inspektor
    def _load_inspector(self):
        self._caption_for = self.selected
        c = None
        if self.selected is not None and 0 <= self.selected < len(self.clips):
            c = self.clips[self.selected]
        if c is None:
            self.insp_title.configure(text=t("insp_none"))
            self.caption_var.set("")
            self.track_var.set("")
            self.start_var.set("")
            self.end_var.set("")
            self._preview_placeholder("preview_pick")
            self._preview_key = None
            return
        self.insp_title.configure(text=t("insp_title", self.selected + 1,
                                         len(self.clips)))
        self.caption_var.set(c.get("caption", ""))
        self.track_var.set(self.tracks[c["track"]]["name"])
        self.start_var.set("%.3f" % c["start"])
        self.end_var.set("%.3f" % c["end"])
        self._schedule_preview(c)

    def _insp_time_apply(self):
        if self.selected is None:
            return
        c = self.clips[self.selected]
        try:
            a = pc.parse_time(self.start_var.get())
            b = pc.parse_time(self.end_var.get())
        except ValueError:
            return
        if a is None or b is None:
            return
        a = max(0.0, min(self.duration, a))
        b = max(0.0, min(self.duration, b))
        if b - a < 0.05:
            return
        if abs(a - c["start"]) < 1e-4 and abs(b - c["end"]) < 1e-4:
            return
        self._snapshot()
        c["start"], c["end"] = a, b
        self._after_edit()

    def _caption_save(self):
        i = self._caption_for
        if i is None or not (0 <= i < len(self.clips)):
            return
        new = self.caption_var.get().strip()
        if self.clips[i].get("caption", "") != new:
            self._snapshot()
            self.clips[i]["caption"] = new
            self.clips[i]["_manual_caption"] = True
            self.clips[i].pop("_generated_caption", None)
            try:
                self.tree.set(str(i), "caption", new)
            except Exception:
                pass
            self._update_stats()
            self.draw_wave()

    def _caption_next(self, _e=None):
        self._caption_save()
        if self.selected is not None and self.selected < len(self.clips) - 1:
            self.selected += 1
            self._syncing = True
            try:
                self.tree.selection_set(str(self.selected))
                self.tree.see(str(self.selected))
            finally:
                self._syncing = False
            self._load_inspector()
            self.draw_wave()
            self.caption_entry.focus_set()
            self.caption_entry.selection_range(0, "end")
        return "break"

    def _caption_untouched(self):
        """Steht im Feld noch nichts, das man behalten will? Leer zaehlt,
        und auch der beim Sprung markierte Text - der waere beim naechsten
        Tastendruck ohnehin weg.
        Is there nothing in the box worth keeping yet - empty, or the text
        still fully selected from the jump (the next key would replace it)?
        """
        txt = self.caption_var.get()
        if not txt:
            return True
        try:
            e = self.caption_entry
            return (e.selection_present()
                    and int(e.index("sel.first")) == 0
                    and int(e.index("sel.last")) >= len(txt))
        except Exception:
            return False

    def _caption_space(self, _e=None):
        """Leertaste im Untertitel-Feld: solange nichts getippt ist, hoert
        man den Clip an - und stoppt ihn mit der Leertaste wieder. Sobald
        Text im Feld steht, ist es eine ganz normale Leertaste.
        Space in the subtitle box plays (and stops) the clip while nothing
        has been typed; after that it is an ordinary space again.
        """
        if not self._caption_untouched():
            return None
        if self._play:
            self._stop_play()
        else:
            self._play_selected()
        return "break"

    def _focus_caption(self):
        if self.selected is None:
            return
        self.caption_entry.focus_set()
        self.caption_entry.selection_range(0, "end")

    # ---- Standbild / frame preview
    def _preview_placeholder(self, key):
        self.preview.delete("all")
        w = int(self.preview.cget("width"))
        h = int(self.preview.cget("height"))
        self.preview.create_rectangle(0, 0, w, h, fill=FIELD, outline="")
        self.preview.create_text(w // 2, h // 2, text=t(key), fill=INK_FAINT,
                                 font=(FONT, 9))

    def _schedule_preview(self, clip):
        if not (self.video_path and self.video_has_stream):
            self._preview_placeholder("preview_none")
            return
        tt = clip["start"] + min(0.4, (clip["end"] - clip["start"]) / 2.0)
        key = int(round(tt * 5))
        if key == self._preview_key:
            return                  # steht schon oder ist unterwegs / shown or pending
        if self._preview_job:
            self.after_cancel(self._preview_job)
            self._preview_job = None
        self._preview_key = key
        if key in self._preview_cache:
            self._show_preview(key, self._preview_cache[key])
            return
        self._preview_job = self.after(220, lambda: self._start_preview(key, tt))

    def _start_preview(self, key, tt):
        self._preview_job = None
        video = self.video_path
        out = os.path.join(self.work, "prev_%d.png" % key)

        def work():
            try:
                pc.extract_frame(video, tt, out, width=px(224))
                self.msgq.put(("preview", (key, out)))
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    def _show_preview(self, key, path):
        if not os.path.isfile(path):
            return
        self._preview_cache[key] = path
        if key != self._preview_key:
            return
        try:
            img = tk.PhotoImage(file=path)
        except Exception:
            return
        self._preview_img = img
        self.preview.delete("all")
        w = int(self.preview.cget("width"))
        h = int(self.preview.cget("height"))
        self.preview.create_image(w // 2, h // 2, image=img, anchor="center")
        if self.selected is not None and 0 <= self.selected < len(self.clips):
            c = self.clips[self.selected]
            col = self.tracks[c["track"]]["color"]
            self.preview.create_rectangle(0, h - px(4), w, h, fill=col,
                                          outline="")

    # ------------------------------------------------------- Clip-Aktionen
    def _delete_selected(self):
        if self.selected is None:
            return
        self._snapshot()
        del self.clips[self.selected]
        self.selected = min(self.selected, len(self.clips) - 1)
        if self.selected < 0:
            self.selected = None
        self.refresh_list()
        self.draw_wave()

    def _split_selected(self):
        if self.selected is None:
            return
        c = self.clips[self.selected]
        # Am Playhead teilen, wenn er im Clip steht, sonst in der Mitte.
        # Split at the playhead if it sits inside the clip, else in the middle.
        mid = (c["start"] + c["end"]) / 2.0
        if self.playhead is not None and c["start"] < self.playhead < c["end"]:
            mid = self.playhead
        if mid - c["start"] < 0.1 or c["end"] - mid < 0.1:
            return
        self._snapshot()
        new = {"start": mid, "end": c["end"], "track": c["track"],
               "caption": ""}
        c["end"] = mid
        self.clips.insert(self.selected + 1, new)
        self._after_edit()

    def _duplicate_selected(self):
        if self.selected is None:
            return
        c = self.clips[self.selected]
        self._snapshot()
        new = dict(c)
        # In die naechste Spur, wenn es eine gibt - dafuer sind Spuren da.
        # Into the next track if there is one - that is what tracks are for.
        if c["track"] + 1 < len(self.tracks):
            new["track"] = c["track"] + 1
        self.clips.append(new)
        self.selected = len(self.clips) - 1
        self._after_edit()

    # ------------------------------------------------------------ Wiedergabe
    def _play_span(self, clip):
        """Welcher Bereich beim Anhoeren laeuft.

        Mit Anlauf (Standard): der Clip plus eine halbe Sekunde an beiden
        Enden - so hoert man, ob die Zeile vorn oder hinten abgeschnitten
        ist. Ohne Anlauf faengt es da an, wo der Zeiger steht: steht er im
        Clip, laeuft es bis zu dessen Ende, steht er ausserhalb, acht
        Sekunden von dort. Ohne Zeiger genau der Clip.

        With the run-up (the default) the clip is played with half a second
        on either side. Without it playback starts where the cursor is:
        inside the clip up to its end, outside it eight seconds from there.
        With no cursor, exactly the clip.
        """
        a, b = float(clip["start"]), float(clip["end"])
        dur = self.duration if self.duration else (b + PLAY_PAD)
        if self.play_pad.get():
            return max(0.0, a - PLAY_PAD), min(dur, b + PLAY_PAD)
        pos = self.playhead
        if pos is None:
            return a, b
        if a <= pos < b - 0.05:
            return pos, b
        if pos < a or pos > b:
            return pos, min(dur, pos + 8.0)
        return a, b

    def _play_pad_changed(self):
        self.cfg["play_pad"] = bool(self.play_pad.get())

    def _play_selected(self):
        if self.selected is None or not self.audio_path:
            return
        a, b = self._play_span(self.clips[self.selected])
        self._play_range(a, b)

    def _play_track(self, i):
        lst = sorted((c for c in self.clips if c["track"] == i),
                     key=lambda c: c["start"])
        if lst:
            a = lst[0]["start"]
            self._play_range(a, min(lst[-1]["end"], a + 90.0))

    def _play_range(self, a, b):
        """
        Spielt [a, b] ab. Ton: sounddevice (wie DubStage), sonst ffplay,
        sonst winsound. Bild: eine PNG-Folge des Ausschnitts laeuft in der
        Vorschau mit. Beides wird im Hintergrund vorbereitet; sobald der Ton
        steht, startet die Uhr.
        Plays [a, b]: sounddevice first, then ffplay, then winsound; the
        preview animates a PNG sequence of the span in sync.
        """
        self._stop_play()
        src = self.vocals_path or self.audio_path
        if not src or b - a <= 0.02:
            return
        self._play_token += 1
        token = self._play_token
        old_dir = os.path.join(self.work, "play_%d" % (token - 1))
        shutil.rmtree(old_dir, ignore_errors=True)
        self._play_frames = None
        self._play_frame_idx = -1
        self.play_btn.configure(text="■  " + t("btn_stop"))
        self._set_status(t("st_playing", b - a))

        video = self.video_path if (self.video_has_stream and b - a <= 25) else None
        work = self.work

        def audio_work():
            data, err = None, None
            try:
                data = pc.decode_pcm(src, a, b)
            except Exception as ex:
                err = str(ex).splitlines()[-1][:120] if str(ex) else "?"
            self.msgq.put(("play_start", (token, data, err)))

        def frames_work():
            outdir = os.path.join(work, "play_%d" % token)
            try:
                pc.extract_frames_range(video, a, b, outdir, fps=PLAY_FPS, width=px(224))
            except Exception:
                pass

        threading.Thread(target=audio_work, daemon=True).start()
        if video:
            self._play_frames = os.path.join(work, "play_%d" % token)
            threading.Thread(target=frames_work, daemon=True).start()
        self._pending_play = (token, a, b)

    def _on_play_start(self, token, data, err):
        """Hauptthread: Ton anwerfen und die Uhr starten / start the clock."""
        if self._pending_play is None or self._pending_play[0] != token:
            return
        _tok, a, b = self._pending_play
        self._pending_play = None
        if err:
            self._log(t("log_noplay", err))
        backend = self._start_audio(data, a, b)
        if not backend:
            self._stop_play()
            return
        if backend != getattr(self, "_last_backend", None):
            self._last_backend = backend
            self._log(t("log_backend", backend))
        self._play = (time.time(), a, b)
        self._tick_playhead()

    def _start_audio(self, data, a, b):
        """Versucht die Backends der Reihe nach / tries the backends in turn."""
        src = self.vocals_path or self.audio_path
        sd = pc.sounddevice()
        if sd is not None and data is not None:
            try:
                sd.stop()
                sd.play(data, 44100)
                return "sounddevice"
            except Exception as ex:
                self._log(t("log_noplay", "sounddevice: %s" % ex))
        fp = pc.ffplay()
        if fp:
            try:
                self.player = subprocess.Popen(
                    [fp, "-nodisp", "-autoexit", "-loglevel", "quiet",
                     "-ss", "%.3f" % a, "-t", "%.3f" % (b - a), src],
                    creationflags=pc._NOWINDOW)
                return "ffplay"
            except Exception as ex:
                self._log(t("log_noplay", "ffplay: %s" % ex))
        if os.name == "nt":
            try:
                import winsound
                tmp = os.path.join(self.work, "_preview.wav")
                if data is not None:
                    pc.write_pcm_wav(tmp, data, 44100)
                else:
                    pc.run([pc.ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
                            "-ss", "%.3f" % a, "-i", src, "-t", "%.3f" % (b - a),
                            "-c:a", "pcm_s16le", tmp])
                winsound.PlaySound(tmp, winsound.SND_FILENAME | winsound.SND_ASYNC)
                return "winsound"
            except Exception as ex:
                self._log(t("log_noplay", "winsound: %s" % ex))
        return None

    def _tick_playhead(self):
        if not self._play:
            return
        t0, a, b = self._play
        pos = a + (time.time() - t0)
        if pos >= b or (self.player and self.player.poll() is not None
                        and pos > a + 0.3):
            self._stop_play()
            return
        self.playhead = pos
        self._draw_playhead()
        self._show_play_frame(pos - a)
        self.after(40, self._tick_playhead)

    def _show_play_frame(self, rel):
        d = self._play_frames
        if not d:
            return
        idx = int(rel * PLAY_FPS) + 1
        if idx == self._play_frame_idx:
            return
        path = os.path.join(d, "f%03d.png" % idx)
        if not os.path.isfile(path):
            return
        try:
            img = tk.PhotoImage(file=path)
        except Exception:
            return
        self._play_frame_idx = idx
        self._preview_img = img
        self.preview.delete("all")
        w = int(self.preview.cget("width"))
        h = int(self.preview.cget("height"))
        self.preview.create_image(w // 2, h // 2, image=img, anchor="center")

    def _stop_play(self):
        self._pending_play = None
        sd = pc.sounddevice()
        if sd is not None:
            try:
                sd.stop()
            except Exception:
                pass
        if self.player and self.player.poll() is None:
            try:
                self.player.terminate()
            except Exception:
                pass
        self.player = None
        if os.name == "nt":
            try:
                import winsound
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        was_playing = self._play is not None
        self._play = None
        try:
            self.play_btn.configure(text="▶  " + t("btn_play"))
        except Exception:
            pass
        self._draw_playhead()
        if was_playing:
            self._set_status(t("ready"))
            # zurueck zum Startbild des Clips / back to the clip's still
            self._preview_key = None
            if self.selected is not None and 0 <= self.selected < len(self.clips):
                self._schedule_preview(self.clips[self.selected])

    def _draw_playhead(self):
        cv = self.canvas
        cv.delete("playhead")
        if self.playhead is None or not len(self.wave_data):
            return
        if not (self.view_a <= self.playhead <= self.view_b):
            return
        x = self._t2x(self.playhead)
        h = cv.winfo_height()
        # Rot nur, solange das Band laeuft - sonst Bernstein (DisDubs-Regel).
        # Red only while the tape rolls, amber when parked (DisDubs' rule).
        col = REC if self._play else AMBER
        cv.create_line(x, 0, x, h, fill=col, width=1, tags="playhead")
        k = px(5)
        cv.create_polygon(x - k, 0, x + k, 0, x, k + px(3), fill=col,
                          outline="", tags="playhead")

    # ------------------------------------------------------------ Wellenform
    def _zoom_all(self):
        self.view_a, self.view_b = 0.0, max(0.5, self.duration)
        self.draw_wave()

    def _zoom_selected(self):
        if self.selected is None:
            return
        c = self.clips[self.selected]
        pad = max(0.3, (c["end"] - c["start"]) * 0.6)
        self.view_a = max(0.0, c["start"] - pad)
        self.view_b = min(self.duration, c["end"] + pad)
        self.draw_wave()

    def _zoom(self, factor, anchor=None):
        if self.duration <= 0:
            return
        span_old = self.view_b - self.view_a
        centre = (self.view_a + self.view_b) / 2.0 if anchor is None else anchor
        span = max(0.3, min(self.duration, span_old * factor))
        # Anker bleibt unter der Maus / keep the anchor under the mouse
        rel = 0.5 if anchor is None else (anchor - self.view_a) / max(1e-6, span_old)
        self.view_a = max(0.0, centre - rel * span)
        self.view_b = min(self.duration, self.view_a + span)
        self.view_a = max(0.0, self.view_b - span)
        self.draw_wave()

    def _scroll_to(self, value):
        if self.duration <= 0 or self._syncing:
            return
        span = self.view_b - self.view_a
        if span >= self.duration:
            return
        start = float(value) * (self.duration - span)
        self.view_a, self.view_b = start, start + span
        self.draw_wave()

    def _scroll_by(self, dt):
        span = self.view_b - self.view_a
        if span >= self.duration:
            return
        a = max(0.0, min(self.duration - span, self.view_a + dt))
        self.view_a, self.view_b = a, a + span
        self.draw_wave()

    def _canvas_wheel(self, event):
        if not len(self.wave_data):
            return
        if event.state & 0x4:      # Strg / Ctrl = Zoom an der Maus
            self._zoom(0.8 if event.delta > 0 else 1.25, anchor=self._x2t(event.x))
        else:
            span = self.view_b - self.view_a
            self._scroll_by(-span * 0.12 if event.delta > 0 else span * 0.12)

    def _tl_width(self):
        return max(1, self.canvas.winfo_width() - GUTTER)

    def _x2t(self, x):
        return self.view_a + ((x - GUTTER) / self._tl_width()) * (self.view_b - self.view_a)

    def _t2x(self, tt):
        span = max(1e-6, self.view_b - self.view_a)
        return GUTTER + (tt - self.view_a) / span * self._tl_width()

    def _lane_top(self, i):
        return RULER_H + WAVE_H + i * LANE_H

    def _lane_at(self, y):
        i = int((y - RULER_H - WAVE_H) // LANE_H)
        if 0 <= i < len(self.tracks):
            return i
        return None

    def _fit_lanes(self):
        """Viele Sprecher: Spuren flacher, damit die Zeitleiste nicht endlos
        waechst. / Many speakers: flatter lanes so the timeline stays usable."""
        global LANE_H
        n = max(1, len(self.tracks))
        base = LANE_FULL if n <= 8 else max(LANE_MIN, int(LANE_FULL * 8 / n))
        LANE_H = px(base)

    def _canvas_height(self):
        self._fit_lanes()
        return RULER_H + WAVE_H + max(1, len(self.tracks)) * LANE_H + ADD_H

    def draw_wave(self):
        cv = self.canvas
        want_h = self._canvas_height()
        if int(cv.cget("height")) != want_h:
            cv.configure(height=want_h)
        cv.delete("all")
        w = max(1, cv.winfo_width())
        h = max(1, cv.winfo_height())

        if not len(self.wave_data) or self.duration <= 0:
            # Angedeutete Welle als Platzhalter - die Flaeche zeigt, was hier
            # entsteht, statt tot zu wirken.
            # A suggested wave as a placeholder: shows what will appear here.
            mid = h / 2.0
            step = px(6)
            for x in range(px(12), w - px(12), step):
                amp = px(5) + px(9) * abs(((x // step) % 18) - 9) / 9.0
                cv.create_line(x, mid - amp, x, mid + amp, fill="#1c1f24",
                               width=max(2, px(3)), capstyle="round")
            msg = cv.create_text(w / 2, mid, fill=INK_DIM, text=t("canvas_empty"),
                                 font=(FONT, 11), width=w - px(120),
                                 justify="center")
            x0, y0, x1, y1 = cv.bbox(msg)
            cv.create_rectangle(x0 - px(18), y0 - px(8), x1 + px(18), y1 + px(8),
                                fill=FIELD, outline="")
            cv.tag_raise(msg)
            return

        span = max(1e-6, self.view_b - self.view_a)
        tw = self._tl_width()
        n = len(self.wave_data)
        a = int(self.view_a / self.duration * n)
        b = int(self.view_b / self.duration * n)
        b = max(a + 2, min(n, b))
        key = (a, b, tw)
        if self._peak_cache[0] == key:
            peaks = self._peak_cache[1]
        else:
            peaks = pc.waveform_peaks(self.wave_data[a:b], tw)
            self._peak_cache = (key, peaks)

        top, bot = RULER_H, RULER_H + WAVE_H

        # ---- Rinne links / gutter
        cv.create_rectangle(0, 0, GUTTER, h, fill=PANEL, outline="")
        cv.create_line(GUTTER, 0, GUTTER, h, fill=LINE)

        # ---- Lineal / ruler: Timecode in Monospace, wie am Schneidetisch
        cv.create_rectangle(GUTTER, 0, w, RULER_H, fill="#16181b", outline="")
        step = self._nice_step(span)
        tt = (int(self.view_a / step)) * step
        while tt <= self.view_b:
            x = self._t2x(tt)
            if x >= GUTTER:
                cv.create_line(x, RULER_H - px(5), x, RULER_H, fill=INK_FAINT)
                cv.create_line(x, bot, x, h, fill=LINE_SOFT)
                cv.create_text(x + px(4), RULER_H / 2, anchor="w", fill=INK_FAINT,
                               text=pc.fmt_time(tt)[:-2], font=(MONO, 8))
            tt += step
        cv.create_line(GUTTER, RULER_H, w, RULER_H, fill=LINE)

        # ---- Wellenform / waveform. Clipspannen getoent in Sprecherfarbe;
        # innerhalb eines Clips leuchtet die Welle in dieser Farbe.
        # Clip spans tinted per speaker; inside a clip the wave lights up.
        mid = (top + bot) / 2.0
        amp = (WAVE_H / 2.0) - px(6)
        tint = [None] * len(peaks)
        for i, c in enumerate(self.clips):
            if c["end"] < self.view_a or c["start"] > self.view_b:
                continue
            x0, x1 = self._t2x(c["start"]), self._t2x(c["end"])
            col = self.tracks[c["track"]]["color"]
            sel = (i == self.selected)
            cv.create_rectangle(max(GUTTER, x0), top + 1, x1, bot,
                                fill=_blend(FIELD, col, 0.22 if sel else 0.12),
                                outline="")
            lit = _blend(FIELD, col, 0.95 if sel else 0.75)
            for x in range(max(0, int(x0 - GUTTER)), min(len(tint), int(x1 - GUTTER) + 1)):
                tint[x] = lit
        # ---- markierter Abschnitt / the marked section
        if self.sel_span:
            sa, sb = self.sel_span
            x0, x1 = self._t2x(sa), self._t2x(sb)
            if x1 > GUTTER and x0 < w:
                x0, x1 = max(GUTTER, x0), min(w, x1)
                cv.create_rectangle(x0, top + 1, x1, bot,
                                    fill=_blend(FIELD, LEADER, 0.14), outline="")
                cv.create_line(x0, top, x0, bot, fill=LEADER)
                cv.create_line(x1, top, x1, bot, fill=LEADER)
        cv.create_line(GUTTER, mid, w, mid, fill=LINE_SOFT)
        for x, (lo, hi) in enumerate(peaks):
            y0 = mid - hi * amp
            y1 = mid - lo * amp
            if abs(y1 - y0) < 1:
                y1 = y0 + 1
            cv.create_line(GUTTER + x, y0, GUTTER + x, y1, fill=tint[x] or WAVE)
        cv.create_line(GUTTER, bot, w, bot, fill=LINE)
        cv.create_text(px(12), mid, anchor="w", fill=INK_FAINT, font=(FONT, 9),
                       text=("Vocals" if self.vocals_path else "Audio"))

        # ---- Spuren / lanes
        for i, tr in enumerate(self.tracks):
            y0 = self._lane_top(i)
            y1 = y0 + LANE_H
            col = tr["color"]
            if i % 2:
                cv.create_rectangle(GUTTER, y0, w, y1, fill=LANE_ALT, outline="")
            cv.create_line(GUTTER, y1, w, y1, fill=LINE_SOFT)
            # Rinne: Farbstreifen + Name / gutter: colour bar + name
            cv.create_rectangle(0, y0 + 1, px(4), y1, fill=col, outline="")
            cv.create_text(px(14), (y0 + y1) / 2, anchor="w", fill=INK,
                           text=self._ellipsize(tr["name"], 15),
                           font=(SLATE_COND, 11 if LANE_H >= px(30) else 9),
                           tags=("lane%d" % i,))
            cv.create_line(0, y1, GUTTER, y1, fill=LINE_SOFT)

        # ---- Clips: Nummer und Text auf dem Streifen, wie ein Rhythmusband
        # Clips: number and line on the strip, like a rhythmo band
        selected = None
        for i, c in enumerate(self.clips):
            if c["end"] < self.view_a or c["start"] > self.view_b:
                continue
            if i == self.selected:
                selected = (i, c)
                continue
            self._draw_clip(cv, i, c, False)
        if selected:
            self._draw_clip(cv, selected[0], selected[1], True)

        # ---- Spur hinzufuegen / add-track row (anklickbar = Bernstein)
        y0 = self._lane_top(len(self.tracks))
        cv.create_text(px(14), y0 + ADD_H / 2, anchor="w", fill=AMBER_DEEP,
                       text=t("add_track_row"), font=(FONT, 9), tags=("addtrack",))

        self._draw_playhead()

        if self.duration > span:
            self._syncing = True
            try:
                self.hscroll.set(self.view_a / max(1e-6, self.duration - span))
            finally:
                self._syncing = False

    def _draw_clip(self, cv, i, c, sel):
        x0, x1 = self._t2x(c["start"]), self._t2x(c["end"])
        x0, x1 = max(GUTTER, x0), max(GUTTER, x1)
        y0 = self._lane_top(c["track"]) + px(4)
        y1 = y0 + LANE_H - px(8)
        col = self.tracks[c["track"]]["color"]
        lane_bg = LANE_ALT if c["track"] % 2 else FIELD
        if sel:
            cv.create_rectangle(x0 - 1, y0 - 1, x1 + 1, y1 + 1, fill=col,
                                outline=AMBER, width=max(2, px(2)))
            # Griffe an den Raendern: hier laesst sich trimmen.
            # Handles on the edges: this is where you trim.
            hh = (y1 - y0) * 0.32
            ym = (y0 + y1) / 2.0
            for gx in (x0 + px(3), x1 - px(3)):
                cv.create_line(gx, ym - hh, gx, ym + hh, fill=AMBER_INK,
                               width=max(2, px(2)))
        else:
            cv.create_rectangle(x0, y0, x1, y1, fill=_blend(lane_bg, col, 0.78),
                                outline="")
        if x1 - x0 > px(18):
            ink = "#101114"
            cv.create_text(x0 + px(8 if sel else 6), (y0 + y1) / 2, anchor="w",
                           fill=ink, text="%d" % (i + 1),
                           font=(SLATE, 10 if LANE_H >= px(30) else 8))
            cap = c.get("caption", "")
            room = x1 - x0 - px(34)
            if cap and room > px(24):
                cv.create_text(x0 + px(26 if sel else 24), (y0 + y1) / 2,
                               anchor="w", fill=ink,
                               text=self._ellipsize(cap, int(room / (6.4 * UI_SCALE))),
                               font=(FONT, 9))

    @staticmethod
    def _ellipsize(text, n):
        text = str(text)
        if n < 2:
            return ""
        return text if len(text) <= n else text[:max(1, n - 1)] + "…"

    @staticmethod
    def _nice_step(span):
        for s in (0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600):
            if span / s <= 12:
                return s
        return 900

    # ------------------------------------------------- Maus auf der Zeitleiste
    def _hit(self, x, y):
        """
        Was liegt unter der Maus? -> ('edge_start'|'edge_end'|'body', i)
        oder ('lane', track) oder ('wave', None) oder ('gutter', track) ...
        """
        if not len(self.wave_data):
            return (None, None)
        if x < GUTTER:
            lane = self._lane_at(y)
            if lane is not None:
                return ("gutter", lane)
            if y >= self._lane_top(len(self.tracks)):
                return ("add", None)
            return (None, None)
        if y < RULER_H:
            return ("ruler", None)
        if y < RULER_H + WAVE_H:
            return ("wave", None)
        lane = self._lane_at(y)
        if lane is None:
            if y >= self._lane_top(len(self.tracks)):
                return ("add", None)
            return (None, None)
        tt = self._x2t(x)
        tol = (self.view_b - self.view_a) / self._tl_width() * EDGE_PX
        # zuerst der gewaehlte Clip, dann die anderen / selected first
        order = list(range(len(self.clips)))
        if self.selected is not None and 0 <= self.selected < len(self.clips):
            order.remove(self.selected)
            order.insert(0, self.selected)
        for i in order:
            c = self.clips[i]
            if c["track"] != lane:
                continue
            if abs(tt - c["end"]) <= tol and c["end"] - c["start"] > 3 * tol:
                return ("edge_end", i)
            if abs(tt - c["start"]) <= tol and c["end"] - c["start"] > 3 * tol:
                return ("edge_start", i)
        for i in order:
            c = self.clips[i]
            if c["track"] == lane and c["start"] <= tt <= c["end"]:
                return ("body", i)
        return ("lane", lane)

    def _canvas_hover(self, event):
        kind, _ref = self._hit(event.x, event.y)
        cur = ""
        if kind in ("edge_start", "edge_end"):
            cur = "sb_h_double_arrow"
        elif kind == "body":
            cur = "fleur"
        elif kind == "lane":
            cur = "crosshair"
        elif kind in ("gutter", "add", "ruler"):
            cur = "hand2"
        self.canvas.configure(cursor=cur)

    def _canvas_down(self, event):
        self.canvas.focus_set()
        kind, ref = self._hit(event.x, event.y)
        if kind is None:
            return
        self._caption_save()
        if kind == "add":
            self.add_track()
            return
        if kind == "gutter":
            self._drag = None
            return
        if kind in ("ruler", "wave"):
            tt = max(0.0, min(self.duration, self._x2t(event.x)))
            self.playhead = tt
            self._drag = ("range", tt)
            if self.sel_span:
                self.sel_span = None       # ein Klick loescht die Markierung
                self.draw_wave()
            self._draw_playhead()
            return
        tt = self._x2t(event.x)
        if kind == "edge_start":
            self.selected = ref
            self._drag = ("start", ref, False)
        elif kind == "edge_end":
            self.selected = ref
            self._drag = ("end", ref, False)
        elif kind == "body":
            self.selected = ref
            c = self.clips[ref]
            self._drag = ("move", ref, False, tt - c["start"], c["track"], event.y)
        else:  # lane -> neuer Clip / new clip
            self.selected = None
            self._drag = ("new", tt, ref)
        self.refresh_list()
        self.draw_wave()

    def _canvas_move(self, event):
        if not self._drag:
            return
        kind = self._drag[0]
        tt = max(0.0, min(self.duration, self._x2t(event.x)))
        if kind == "range":
            self.playhead = tt
            self.canvas.delete("selpreview")
            t0 = self._drag[1]
            if abs(tt - t0) > 0.01:
                self.canvas.create_rectangle(
                    self._t2x(min(t0, tt)), RULER_H + 1, self._t2x(max(t0, tt)),
                    RULER_H + WAVE_H, outline=LEADER, width=1, dash=(4, 3),
                    tags="selpreview")
            self._draw_playhead()
            return
        if kind == "new":
            _k, t0, lane = self._drag
            self.canvas.delete("newsel")
            y0 = self._lane_top(lane) + px(4)
            self.canvas.create_rectangle(self._t2x(t0), y0, self._t2x(tt),
                                         y0 + LANE_H - px(8), outline=AMBER,
                                         width=max(2, px(2)), dash=(5, 3),
                                         tags="newsel")
            return
        # trimmen oder verschieben / trim or move: erst beim ersten Ruck
        # ein Undo-Punkt / first real motion pushes the undo point
        ref = self._drag[1]
        c = self.clips[ref]
        if not self._drag[2]:
            self._snapshot()
            self._drag = (self._drag[0], ref, True) + tuple(self._drag[3:])
        if kind == "start":
            c["start"] = max(0.0, min(tt, c["end"] - 0.05))
        elif kind == "end":
            c["end"] = min(self.duration, max(tt, c["start"] + 0.05))
        elif kind == "move":
            _k, _r, _s, grab, lane0, y_start = self._drag
            length = c["end"] - c["start"]
            a = max(0.0, min(self.duration - length, tt - grab))
            c["start"], c["end"] = a, a + length
            lane = self._lane_at(event.y)
            if lane is not None:
                c["track"] = lane
        self.draw_wave()
        # Inspektor live / live inspector
        self.start_var.set("%.3f" % c["start"])
        self.end_var.set("%.3f" % c["end"])
        self.track_var.set(self.tracks[c["track"]]["name"])

    def _canvas_up(self, event):
        if not self._drag:
            return
        drag = self._drag
        self._drag = None
        self.canvas.delete("newsel")
        self.canvas.delete("selpreview")
        kind = drag[0]
        if kind == "range":
            t0 = drag[1]
            tt = max(0.0, min(self.duration, self._x2t(event.x)))
            a, b = min(t0, tt), max(t0, tt)
            # Ein Klick ohne Ziehen ist keine Markierung, nur der Zeiger.
            self.sel_span = (a, b) if (b - a) >= 0.05 else None
            if self.sel_span:
                self._set_status(t("sel_hint", pc.fmt_time(a), pc.fmt_time(b),
                                   pc.fmt_time(b - a)))
            self.draw_wave()
            return
        if kind == "new":
            _k, t0, lane = drag
            tt = max(0.0, min(self.duration, self._x2t(event.x)))
            a, b = min(t0, tt), max(t0, tt)
            if b - a >= 0.15:
                self._snapshot()
                new = {"start": a, "end": b, "track": lane, "caption": ""}
                self.clips.append(new)
                self.selected = len(self.clips) - 1
                self._after_edit()
                return
        self._after_edit()

    def _canvas_double(self, event):
        kind, ref = self._hit(event.x, event.y)
        if kind == "gutter":
            self.rename_track(ref)
        elif kind == "body":
            self.selected = ref
            self.refresh_list()
            self._play_selected()
        elif kind in ("wave", "ruler"):
            # ab hier 8 Sekunden anhoeren / listen from here for 8 seconds
            a = max(0.0, min(self.duration, self._x2t(event.x)))
            self._play_range(a, min(self.duration, a + 8.0))

    def _canvas_right(self, event):
        self._caption_save()
        kind, ref = self._hit(event.x, event.y)
        if kind == "gutter" or (kind in ("lane", "body", "edge_start", "edge_end")
                                and self.tracks):
            if kind != "gutter":
                if kind == "lane":
                    lane = ref
                else:
                    lane = self.clips[ref]["track"]
                    self.selected = ref
                    self.refresh_list()
                    self.draw_wave()
            else:
                lane = ref
            m = self._menu(self)
            m.add_command(label=t("menu_rename"), command=lambda: self.rename_track(lane))
            m.add_command(label=t("menu_color"), command=lambda: self.recolor_track(lane))
            m.add_command(label=t("menu_sel_all"), command=lambda: self._play_track(lane))
            m.add_separator()
            m.add_command(label=t("menu_up"), command=lambda: self.move_track(lane, -1),
                          state="normal" if lane > 0 else "disabled")
            m.add_command(label=t("menu_down"), command=lambda: self.move_track(lane, 1),
                          state="normal" if lane < len(self.tracks) - 1 else "disabled")
            m.add_separator()
            m.add_command(label=t("menu_del"), command=lambda: self.delete_track(lane),
                          state="normal" if len(self.tracks) > 1 else "disabled")
            if kind in ("body", "edge_start", "edge_end"):
                m.add_separator()
                m.add_command(label=t("btn_split"), command=self._split_selected)
                m.add_command(label=t("btn_dup"), command=self._duplicate_selected)
                m.add_command(label=t("btn_delete"), command=self._delete_selected)
            try:
                m.tk_popup(event.x_root, event.y_root)
            finally:
                m.grab_release()
        elif kind in ("wave", "ruler") and self.duration > 0:
            at = max(0.0, min(self.duration, self._x2t(event.x)))
            m = self._menu(self)
            if self.sel_span:
                sa, sb = self.sel_span
                m.add_command(label=t("sel_cut_out", pc.fmt_time(sa),
                                      pc.fmt_time(sb)),
                              command=self.cut_out_selection)
                m.add_command(label=t("sel_keep", pc.fmt_time(sa),
                                      pc.fmt_time(sb)),
                              command=self.keep_selection)
                m.add_separator()
            m.add_command(label=t("cut_before", pc.fmt_time(at)),
                          command=lambda: self.cut_scene(at, False))
            m.add_command(label=t("cut_after", pc.fmt_time(at)),
                          command=lambda: self.cut_scene(at, True))
            try:
                m.tk_popup(event.x_root, event.y_root)
            finally:
                m.grab_release()

    # ------------------------------------------------------------ Untertitel
    def import_subs_file(self):
        if not self.clips:
            messagebox.showinfo(t("dlg_noclips_t"), t("dlg_noclips"))
            return
        p = filedialog.askopenfilename(
            title=t("dlg_sub_t"),
            filetypes=[(t("dlg_sub_filter"), "*.srt *.vtt"),
                       (t("dlg_allfiles"), "*.*")])
        if not p:
            return
        try:
            cues = pc.read_subtitle_file(p)
        except Exception as ex:
            messagebox.showerror(t("dlg_err"), str(ex))
            return
        self._apply_cues(cues, self.src_offset)

    def fetch_subs_youtube(self):
        if not self.clips:
            messagebox.showinfo(t("dlg_noclips_t"), t("dlg_noclips"))
            return
        url = self.source_url or (self.url_var.get().strip()
                                  if self.src_mode.get() == "url" else "")
        if not url or not url.lower().startswith(("http://", "https://")):
            messagebox.showinfo(t("subs_over_t"), t("subs_notyt"))
            return
        offset = self.src_offset

        def work():
            self._set_status(t("st_subs"), 20)
            path = pc.fetch_youtube_subs(url, self.work, langs=self._sub_langs(),
                                         log=self._log)
            self._fetched_cues = pc.read_subtitle_file(path) if path else []
            self._set_status(t("st_subs"), 100)

        def done():
            cues = getattr(self, "_fetched_cues", [])
            self._apply_cues(cues, offset)
        self._bg(work, on_done=done)

    def _apply_cues(self, cues, offset):
        if not cues:
            messagebox.showinfo(t("subs_over_t"), t("subs_none"))
            return
        overwrite = messagebox.askyesno(t("subs_over_t"), t("subs_over", len(cues)))
        self._caption_save()
        self._snapshot()
        n = pc.assign_captions(self.clips, cues, offset=offset, overwrite=overwrite)
        self._log(t("subs_done", n))
        self.refresh_list()
        self.draw_wave()

    def transcribe_dialog(self):
        """Whisper-Untertitel: Sprache, Modell, Geraet waehlen und los."""
        if self.busy:
            messagebox.showinfo(t("dlg_busy_t"), t("dlg_busy"))
            return
        if not self.audio_path or not self.clips:
            messagebox.showinfo(t("dlg_first_t"), t("dlg_first"))
            return
        dlg = tk.Toplevel(self)
        dlg.title(t("asr_t"))
        dlg.configure(bg=BG)
        dlg.transient(self)
        dlg.resizable(False, False)
        body = ttk.Frame(dlg, padding=14)
        body.pack(fill="both", expand=True)
        row = ttk.Frame(body)
        row.pack(fill="x")
        ttk.Label(row, text=t("asr_language")).pack(side="left")
        lang = ttk.Combobox(row, textvariable=self.asr_language,
                            values=asr.LANGUAGES, width=6)
        lang.pack(side="left", padx=(6, 14))
        ttk.Label(row, text=t("asr_model")).pack(side="left")
        ttk.Combobox(row, textvariable=self.asr_model, values=asr.MODELS,
                     state="readonly", width=10).pack(side="left", padx=(6, 14))
        ttk.Label(row, text=t("asr_device")).pack(side="left")
        ttk.Combobox(row, textvariable=self.asr_device, values=("cpu", "cuda"),
                     state="readonly", width=6).pack(side="left", padx=(6, 0))
        ttk.Checkbutton(body, text=t("asr_replace"),
                        variable=self.asr_replace).pack(anchor="w", pady=(10, 0))
        ttk.Label(body, text=t("asr_hint"), style="Dim.TLabel",
                  justify="left").pack(anchor="w", pady=(8, 0))
        act = ttk.Frame(body)
        act.pack(fill="x", pady=(12, 0))

        def go():
            if not self.asr_language.get().strip():
                messagebox.showinfo(t("asr_t"), t("asr_language_required"),
                                    parent=dlg)
                return
            dlg.destroy()
            self.start_transcribe()
        ttk.Button(act, text=t("asr_generate"), style="Accent.TButton",
                   command=go).pack(side="right")
        lang.focus_set()
        dlg.bind("<Return>", lambda e: go())
        dlg.bind("<Escape>", lambda e: dlg.destroy())

    def start_transcribe(self):
        if self.busy or not self.audio_path or not self.clips:
            return
        language = self.asr_language.get().strip().lower()
        if not language:
            return
        self._caption_save()
        self._save_cfg()
        # Getrennte Stimmen erkennt Whisper sauberer als den Mix.
        media = self.vocals_path or self.audio_path
        model, device = self.asr_model.get(), self.asr_device.get()
        overwrite = bool(self.asr_replace.get())
        clips = [dict(c) for c in self.clips]
        result = {}

        def progress(message, percent):
            self._log(message)
            self._set_status(t("st_asr") + "  " + message, percent)

        def work():
            try:
                transcript = asr.transcribe(media, language, model, device, progress)
            except Exception as exc:
                raise RuntimeError(t("asr_error", exc)) from exc
            if pc.cancelled():
                raise pc.Cancelled(pc.M("cancelled"))
            result["transcript"] = transcript
            result["captions"] = asr.map_captions(transcript, clips)

        def done():
            self._snapshot()
            self.transcript = result["transcript"]
            asr.apply_captions(self.clips, result["captions"], overwrite=overwrite)
            self._remap_key = self._timing_key()
            filled = sum(1 for c, text in zip(self.clips, result["captions"])
                         if text and c.get("caption") == text)
            self._log(t("subs_done", filled))
            empty = [str(i + 1) for i, text in enumerate(result["captions"])
                     if not text]
            if empty:
                self._log(t("asr_empty", ", ".join(empty)))
            self.refresh_list()
            self.draw_wave()
        self._bg(work, on_done=done, what=t("asr_t"))

    def _timing_key(self):
        return tuple((round(c["start"], 3), round(c["end"], 3)) for c in self.clips)

    def _remap_captions(self):
        """Erkannte Texte folgen geaenderten Clipgrenzen; Handkorrekturen bleiben.
        Generated text follows changed clip edges; manual edits are kept."""
        if self.transcript is None or not self.clips:
            return
        key = self._timing_key()
        if key == self._remap_key:
            return
        self._remap_key = key
        asr.apply_captions(self.clips, asr.map_captions(self.transcript, self.clips),
                           remap=True)

    def clear_captions(self):
        if not any(c.get("caption") for c in self.clips):
            return
        self._snapshot()
        for c in self.clips:
            c["caption"] = ""
            c["_manual_caption"] = True      # nicht wieder auffuellen / keep empty
            c.pop("_generated_caption", None)
        self.refresh_list()
        self.draw_wave()

    # -------------------------------------------------------------- BAUEN
    def start_build(self, then=None):
        self._caption_save()
        if not self.clips:
            messagebox.showinfo(t("dlg_noclips_t"), t("dlg_noclips"))
            return
        name = pc.safe_name(self.pack_name.get(), "Mein_Pack")
        self.pack_name.set(name)
        dub = bool(self.is_dub.get())

        # --- Vorabpruefung / pre-flight (DisDubs + DubStage)
        default_names = (t("track_default"), "Voice", "Stimme") + \
            tuple(t("track_new", i) for i in range(1, len(self.tracks) + 2))
        warns = pc.disdubs_check(
            self.tracks, self.clips, duration=self.duration, dub=dub,
            has_backing=bool(self.backing_path), has_video=self.video_has_stream,
            default_names=default_names)
        if warns:
            body = "\n".join("• " + w for w in warns[:8])
            if not messagebox.askyesno(t("dlg_check_t"), t("dlg_check", body)):
                return

        # --- vorhandener Pack / existing pack
        os.makedirs(OUT_DIR, exist_ok=True)
        dest = os.path.join(OUT_DIR, name)
        opened = (getattr(self, "_opened_meta", None) or {}).get("folder")
        same_as_opened = opened and os.path.normcase(os.path.abspath(opened)) == \
            os.path.normcase(os.path.abspath(dest))
        if os.path.exists(dest) and dest != self.built_path and not same_as_opened:
            alt = name
            k = 2
            while os.path.exists(os.path.join(OUT_DIR, alt)):
                alt = "%s_%d" % (name, k)
                k += 1
            if not messagebox.askyesno(t("dlg_exists_t"), t("dlg_exists", name, alt)):
                name = alt
                self.pack_name.set(name)

        self._save_cfg()
        clips = sorted([dict(c) for c in self.clips],
                       key=lambda c: (c["start"], c["track"]))
        tracks = [dict(tr) for tr in self.tracks]
        opts = {"dub": dub, "author": self.author.get().strip(),
                "vheight": int(self.vheight.get()),
                "has_video": self.video_has_stream,
                "transcript": self.transcript}
        self._build_then = then
        self.built_path = None
        self._bg(lambda: self._do_build(name, clips, tracks, opts),
                 on_done=self._after_build, what=t("build"))

    def _do_build(self, name, clips, tracks, opts):
        captions = {}
        os.makedirs(OUT_DIR, exist_ok=True)
        final = os.path.join(OUT_DIR, name)
        # Erst in einen Nebenordner bauen, dann tauschen: ein Abbruch laesst
        # den alten Pack heil. / build beside, swap on success
        dest = final + ".building"
        if os.path.exists(dest):
            shutil.rmtree(dest)
        os.makedirs(dest)
        dub = opts["dub"]
        src_audio = self.vocals_path or self.audio_path
        transcript = opts.get("transcript")
        author = opts["author"]
        try:
            lines = [t("ts_head", name)]
            total = len(clips)
            for i, c in enumerate(clips, 1):
                speaker = tracks[c["track"]]["name"] if 0 <= c["track"] < len(tracks) \
                    else "Voice"
                fn = pc.clip_filename(i, speaker, c["start"], dub=dub)
                c["file"] = fn
                self._set_status(t("st_clip", i, total), 3 + 45 * i / max(1, total))
                pc.export_clip(src_audio, c["start"], c["end"],
                               os.path.join(dest, fn))
                cap = (c.get("caption") or "").strip()
                if cap:
                    captions[fn] = cap
                lines.append("%-44s %10.3f   %5.2fs   %-16s%s"
                             % (fn, c["start"], c["end"] - c["start"], speaker,
                                "   | " + cap if cap else ""))
                self._log("  %s   @ %.3f s%s" % (fn, c["start"],
                                                 "   | " + cap if cap else ""))

            if captions:
                pc.write_captions(dest, captions)
                self._log("  %s (%d)" % (pc.CAPTION_FILE, len(captions)))
            if dub and transcript is not None:
                outs = asr.subtitle_outputs(transcript)
                asr.write_outputs(dest, outs)
                self._log("  " + ", ".join(sorted(outs)))

            if dub and self.backing_path and os.path.isfile(self.backing_path):
                self._phase(t("st_backing"), 48, 55)
                pc.export_backing_track(self.backing_path,
                                        os.path.join(dest, "_backing_track.wav"),
                                        log=self._log)
                self._log("  _backing_track.wav")

            if dub and opts["has_video"]:
                out_video = os.path.join(dest, "dub_video.mp4")
                if self.video_from_pack:
                    self._phase(t("st_video_copy"), 55, 95)
                    shutil.copy2(self.video_path, out_video)
                else:
                    self._phase(t("st_video"), 55, 95)
                    pc.convert_video(self.video_path, out_video,
                                     max_height=opts["vheight"], log=self._log,
                                     progress=self._set_progress)
                self._log("  dub_video.mp4")
            elif dub:
                # Quelle ohne Bild: Standbild-Video aus Cover oder dunkler
                # Karte, damit der Pack abspielbar bleibt. / still video
                self._phase(t("st_still"), 55, 95)
                self._log(t("st_novideo"))
                cover = pc.extract_cover(self.video_path,
                                         os.path.join(self.work, "cover.png"))
                pc.make_still_video(self.audio_path,
                                    os.path.join(dest, "dub_video.mp4"),
                                    image=cover, max_height=opts["vheight"],
                                    log=self._log, progress=self._set_progress)
                self._log("  dub_video.mp4 (%s)" % ("cover" if cover else "card"))
            if dub:
                with open(os.path.join(dest, "_TIMESTAMPS.txt"), "w",
                          encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")

            speakers = ", ".join(tr["name"] for tr in tracks)
            pc.write_pack_info(dest, name.replace("_", " "),
                               [author] if author else None)
            pc.write_project(dest, {
                "version": 1,
                "app": "DubForge",
                "dubforge_version": upd.VERSION,
                "tracks": tracks,
                "clips": [{"start": round(c["start"], 3), "end": round(c["end"], 3),
                           "track": c["track"], "caption": c.get("caption", ""),
                           "file": c.get("file", "")} for c in clips],
                "meta": {"author": author, "source_url": self.source_url,
                         "offset": self.src_offset, "vheight": str(opts["vheight"]),
                         "dub": dub},
            })
            with open(os.path.join(dest, "_README.txt"), "w", encoding="utf-8") as f:
                f.write(t("readme", name,
                          t("type_dub") if dub else t("type_voice"), len(clips),
                          speakers))
                if dub:
                    f.write(t("readme_dub"))

            # tauschen / swap
            self._set_status(t("st_built", final), 98)
            if os.path.exists(final):
                shutil.rmtree(final)
            os.replace(dest, final)
        except BaseException:
            shutil.rmtree(dest, ignore_errors=True)
            raise
        self._built_result = (final, dub, len(clips), len(tracks))
        self._set_status(t("st_built", final), 100)

    def _after_build(self):
        res = getattr(self, "_built_result", None)
        if not res:
            return
        self._built_result = None
        path, dub, n_clips, n_tracks = res
        self.built_path = path
        self.built_dub = dub
        self.built_info = (time.strftime("%H:%M"), n_clips)
        self.dirty = False
        self._update_built_label()
        then = getattr(self, "_build_then", None)
        self._build_then = None
        if then:
            then()
            return
        self._built_dialog(path, dub, n_clips, n_tracks)

    def _update_built_label(self):
        try:
            if self.built_info and self.built_path:
                self.built_lbl.configure(text=t("built_at", *self.built_info))
            else:
                self.built_lbl.configure(text="")
        except Exception:
            pass

    def _built_dialog(self, path, dub, n_clips, n_tracks):
        """Drei Wege nach dem Bauen: ZIP fuer DisDubs, Ordner, Schliessen."""
        parts = t("dlg_built_parts", pc.disdubs_parts(self.tracks, self.clips)) \
            if dub and n_tracks > 1 else ""
        dlg = tk.Toplevel(self)
        dlg.title(t("dlg_built_t"))
        dlg.configure(bg=BG)
        dlg.transient(self)
        dlg.resizable(False, False)
        frm = ttk.Frame(dlg, padding=16)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=t("dlg_built", path, n_clips, n_tracks, parts),
                  wraplength=520, justify="left").pack(anchor="w")
        row = ttk.Frame(frm)
        row.pack(fill="x", pady=(14, 0))

        def close():
            dlg.destroy()

        def do_zip():
            close()
            self.zip_pack()

        def do_open():
            close()
            self._open_folder(path)
        if dub:
            ttk.Button(row, text=t("btn_zip_now"), style="Go.TButton",
                       command=do_zip).pack(side="left")
        ttk.Button(row, text=t("btn_open_folder"),
                   command=do_open).pack(side="left", padx=8)
        ttk.Button(row, text=t("install"), command=lambda: (close(), self.install())
                   ).pack(side="left")
        ttk.Button(row, text=t("btn_close"), command=close).pack(side="right")
        dlg.bind("<Escape>", lambda e: close())
        dlg.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - dlg.winfo_width()) // 2
        y = self.winfo_rooty() + (self.winfo_height() - dlg.winfo_height()) // 3
        dlg.geometry("+%d+%d" % (max(0, x), max(0, y)))
        dlg.grab_set()
        dlg.focus_set()

    def _ensure_built(self, then):
        """Zip/Copy: gebaut und aktuell? Sonst anbieten, erst zu bauen."""
        path = self.built_path
        if not path or not os.path.isdir(path):
            if self.clips:
                if messagebox.askyesno(t("dlg_nobuild_t"), t("dlg_rebuild")):
                    self.start_build(then=then)
            else:
                messagebox.showinfo(t("dlg_nobuild_t"), t("dlg_nobuild"))
            return False
        if self.dirty:
            if messagebox.askyesno(t("dlg_rebuild_t"), t("dlg_rebuild")):
                self.start_build(then=then)
                return False
        return True

    def zip_pack(self):
        if not self._ensure_built(self.zip_pack):
            return
        path = self.built_path
        if not self.built_dub:
            messagebox.showinfo(t("zip"), t("dlg_voice_zip"))
            return

        def work():
            self._set_status(t("st_zip"), None)
            self._zip_path = pc.zip_pack(path)
            self._set_status(t("st_zipped", self._zip_path), 100)

        def done():
            z = getattr(self, "_zip_path", None)
            if z:
                self._log(t("st_zipped", z))
                if messagebox.askyesno(t("dlg_done_t"), t("dlg_zip_done", z)):
                    self._open_folder(os.path.dirname(z))
        self._bg(work, on_done=done, what=t("zip"))

    def install(self):
        if not self._ensure_built(self.install):
            return
        path = self.built_path
        target = self.target_dir.get().strip()
        if not target or not os.path.isdir(target):
            self._pick_target()
            target = self.target_dir.get().strip()
        if not target or not os.path.isdir(target):
            messagebox.showerror(t("dlg_notgt_t"), t("dlg_notgt"))
            return
        try:
            dest = pc.copy_pack(path, target)
        except Exception as ex:
            messagebox.showerror(t("dlg_copyfail"), str(ex))
            return
        self._save_cfg()
        self._log(t("log_copied", dest))
        if messagebox.askyesno(t("dlg_copied_t"), t("dlg_copied", dest)):
            self._open_folder(dest)

    # -------------------------------------------------------------- Schluss
    def _save_cfg(self):
        self.cfg.update({
            "lang": LANG,
            "asr_language": self.asr_language.get().strip().lower(),
            "asr_model": self.asr_model.get(),
            "asr_device": self.asr_device.get(),
            "src_mode": self.src_mode.get(),
            "last_url": self.url_var.get(),
            "t_start": self.t_start.get(),
            "t_end": self.t_end.get(),
            "separate": self.sep_var.get(),
            "sens": float(self.sens.get()),
            "maxlen": float(self.maxlen.get()),
            "pack_name": self.pack_name.get(),
            "author": self.author.get(),
            "is_dub": self.is_dub.get(),
            "vheight": self.vheight.get(),
            "target_dir": self.target_dir.get(),
            "log_open": self.log_open,
            "play_pad": bool(self.play_pad.get()),
        })
        try:
            if self.state() == "normal":
                self.cfg["geometry"] = self.geometry()
                self.cfg["ui_scale"] = UI_SCALE
        except Exception:
            pass
        save_cfg(self.cfg)

    def destroy(self):
        for attr in ("_pump_id", "_upd_id"):
            try:
                if getattr(self, attr, None):
                    self.after_cancel(getattr(self, attr))
            except Exception:
                pass
        self._pump_id = None
        super().destroy()

    def _on_close(self):
        if self.busy:
            if not messagebox.askyesno(t("dlg_abort_t"),
                                       t("dlg_abort", self.busy_what or "?")):
                return
            pc.cancel()
        elif self.clips and self.dirty:
            if not messagebox.askyesno(t("dlg_unsaved_t"), t("dlg_unsaved")):
                return

        # Aufraeumen darf das Beenden nicht verhindern: beim Update wartet
        # ein Skript darauf, dass dieser Prozess wirklich verschwindet.
        # Cleanup must never block the exit: during an update a script is
        # waiting for this process to actually go away.
        def close_log():
            if self._logfile:
                self._logfile.close()

        for step in (self._save_cfg, self._stop_play, pc.cancel,
                     lambda: shutil.rmtree(self.work, ignore_errors=True),
                     close_log):
            try:
                step()
            except Exception:
                pass
        self.destroy()

    # ---- Von/Bis leeren, wenn ein anderer Link kommt / clear span on new URL
    def _url_span_guard(self):
        self._span_url = self.url_var.get().strip()

        def changed(*_a):
            cur = self.url_var.get().strip()
            if cur == self._span_url:
                return
            if self.src_mode.get() == "url" and self._span_url and \
                    (self.t_start.get().strip() or self.t_end.get().strip()):
                self.t_start.set("")
                self.t_end.set("")
            self._span_url = cur
        try:
            self.url_var.trace_add("write", changed)
        except Exception:
            pass


def _main():
    appwin.set_app_id("DubForge")
    appwin.set_dpi_aware()
    try:
        app = App()
    except Exception:
        # Schon der Start ging schief: wenigstens sagen, warum.
        # Even the start failed: at least say why.
        err = traceback.format_exc()
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(err)
        except Exception:
            pass
        try:
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror("DubForge", err[-1500:])
        except Exception:
            pass
        raise
    app.mainloop()


if __name__ == "__main__":
    _main()
