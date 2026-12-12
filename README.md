# UpKeep – hält deine 24/7-Apps aktuell und am Laufen

Du hast eine App (Bot, Miner, Server, Tool …), die rund um die Uhr laufen soll und von GitHub kommt?
UpKeep macht daraus einen **Update-Service**, und zwar ohne dass UpKeep selbst offen sein muss:

> **22:00 Uhr** → App sauber beenden → Update holen → nur das ersetzen, was du willst → App wieder starten

Das erledigt eine **.bat**, die UpKeep erzeugt und in die **Windows-Aufgabenplanung** einträgt.

**[⬇ UpKeep.exe herunterladen](https://github.com/y1keee/UpKeep/releases/latest)**

## Zwei Arten von Quellen
| | **GitHub-Release** (fertige Dateien) | **Git-Repo** (Quellcode) |
|---|---|---|
| Beispiel | `github.com/DevilXD/TwitchDropsMiner/releases/tag/dev-build` | `github.com/user/mein-bot` |
| Update | lädt die Release-Datei (.zip/.exe), entpackt sie | `git pull --ff-only` (+ optional Build-Befehl) |
| Was wird ersetzt | **nur die Einträge, die du anhakst** | was sich im Repo geändert hat |
| Voraussetzung | – | [Git für Windows](https://git-scm.com) |

Einen GitHub-Link kannst du einfach einfügen. UpKeep erkennt, ob es ein Release oder ein Repo ist.

## Neuen Task erstellen
1. **Quelle:** Release-Link einfügen → **Laden** → Datei wählen (z. B. `…Windows.zip`). Oder: Repo-Ordner wählen bzw. klonen.
2. **Hauptordner auf deinem PC:** Dort liegt die App bzw. dorthin wird sie installiert. Die .bat kennt diesen Ordner fest.
3. **🔍 Inhalt scannen:** UpKeep zeigt dir alles, was im Release steckt, als Baum mit Haken:
   - ☑ **angehakt**: wird bei jedem Update ersetzt
   - ☐ **nicht angehakt**: bleibt, wie es ist (wird nur angelegt, wenn es fehlt)
   - Dateien, die gar nicht im Release stecken (Einstellungen, Cookies, Logs …), werden **nie** angefasst.
4. **Wann:** täglich um eine Uhrzeit (z. B. 22:00), im Intervall oder bei der Windows-Anmeldung
5. **App am Laufen halten** (wird nach dem Scan automatisch vorgeschlagen):
   Startbefehl · Fenster normal/minimiert/versteckt · neu starten nur bei Updates oder immer ·
   **App bei Anmeldung starten** · **Absturz-Wächter** (alle 5 Min)
6. **„In Windows eintragen“** → speichern. Beim ersten Speichern wird gleich installiert. Danach kannst du UpKeep schließen.

## Was die .bat zur geplanten Zeit macht
1. Prüfen, ob es eine neue Version gibt (Release: Datei-ID/Datum · Git: neue Commits)
2. Nein → App läuft weiter (läuft sie nicht, wird sie gestartet)
3. Ja → **App beenden**: erst höflich (Fenster schließen), nach der Wartezeit hart
4. Update einspielen: nur ausgewählte Dateien bzw. `git pull`
5. **App starten**. Auch wenn etwas schiefging, damit dein Dienst nicht ausfällt.

## Wo liegt was
| | |
|---|---|
| Skripte | `%APPDATA%\UpKeep\tasks\<id>.bat` |
| Helfer | `%APPDATA%\UpKeep\tasks\appctl.ps1` (App starten/stoppen) · `relupd.ps1` (Release-Update) |
| Windows-Aufgaben | Aufgabenplanung → Ordner **UpKeep** |
| Log | `%APPDATA%\UpKeep\activity.log` |

**📍 „Wo liegt was?“** an jedem Task zeigt dir genau diese Orte für den jeweiligen Task: die Windows-Aufgabe, die .bat, alle Hilfsdateien und den Hauptordner, jeweils mit „Zeigen“ und „Kopieren“. Dort stehen auch die Befehle, mit denen du alles im Notfall von Hand entfernst.

Findet UpKeep in der Aufgabenplanung eine Aufgabe, zu der es keinen Task mehr gibt, erscheint oben ein Hinweis, über den du sie löschen kannst.

Die .bat kannst du auch selbst aufrufen: `<id>.bat` = Update · `force` = Release neu installieren · `start | stop | restart | ensure` = App steuern.

## Selbst bauen
```bat
build.bat
```
Das Skript legt eine venv an, installiert `customtkinter`, `pystray`, `pillow` und `pyinstaller` und erzeugt `dist\UpKeep.exe`.

## Lizenz
[MIT](LICENSE)
