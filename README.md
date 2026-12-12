# RepoPilot – Update-Service für deine 24/7-Apps

Du hast eine App (Bot, Server, Tool …), die rund um die Uhr laufen soll und aus einem Git-Repo kommt?
RepoPilot macht daraus einen **Update-Service**, ganz ohne dass RepoPilot selbst laufen muss:

> **22:00 Uhr** → App sauber beenden → `git pull` (+ optional `npm install` / Build) → App wieder starten

Das erledigt eine **.bat**, die RepoPilot erzeugt und in die **Windows-Aufgabenplanung** einträgt.

**[⬇ RepoPilot.exe herunterladen](https://github.com/y1keee/RepoPilot/releases/latest)**. Voraussetzung: [Git für Windows](https://git-scm.com)

## So geht's
1. **＋ Neue Kachel bauen** und das Repo wählen (vorhandener Ordner oder direkt per GitHub-URL klonen)
2. **Wann** soll aktualisiert werden?
   - **Täglich**: Uhrzeit + Wochentage, z. B. Mo–So um 22:00 (verpasste Termine holt Windows nach)
   - **Intervall**: alle 5 Min bis 12 Std
   - **Bei Anmeldung**: einmal nach dem Windows-Login
3. **App am Laufen halten** (optional)
   - Startbefehl, wird im Repo-Ordner ausgeführt: `python bot.py`, `npm start`, `MeineApp.exe` …
   - Fenster: normal / minimiert / versteckt
   - Neu starten: **nur bei Updates** oder **immer** zur geplanten Zeit
   - **App bei Windows-Anmeldung starten**, damit sie nach einem Neustart wieder läuft
   - **Absturz-Wächter**: prüft alle 5 Min und startet die App ggf. neu
4. **„In Windows eintragen“** einschalten und speichern. Fertig, RepoPilot kannst du jetzt schließen.

## Was die .bat zur geplanten Zeit macht
1. `git fetch` und prüfen, ob es neue Commits gibt
2. Keine Updates → App läuft einfach weiter (läuft sie nicht, wird sie gestartet)
3. Updates da → **App beenden**: erst höflich (Fenster schließen), nach der Wartezeit hart
4. `git pull --ff-only` → optional dein Nach-Update-Befehl → **App starten**
5. Schlägt etwas fehl, wird die App trotzdem wieder gestartet. Dein Dienst bleibt nicht aus.

Lokale Änderungen oder abweichende Stände werden **nie** überschrieben, sondern übersprungen (außer du schaltest Autostash ein).

## Wo liegt was
| | |
|---|---|
| Skripte | `%APPDATA%\RepoPilot\tasks\<id>.bat` (📄 auf der Kachel zeigt sie) |
| App-Steuerung | `%APPDATA%\RepoPilot\tasks\appctl.ps1` |
| Windows-Aufgaben | Aufgabenplanung → Ordner **RepoPilot** |
| Log | `%APPDATA%\RepoPilot\activity.log` |

Die .bat kannst du auch selbst aufrufen: `<id>.bat` = Update, `<id>.bat start | stop | restart | ensure` = App steuern.

## Auf der Kachel
⟳ jetzt updaten · ▶ ■ ↻ App starten/stoppen/neu starten · 📄 .bat zeigen · 🌐 GitHub · 📂 Ordner · ✎ bearbeiten · ✕ löschen

Weitere Funktionen: Ordner scannen, Kacheln exportieren/importieren (JSON), alle Aufgaben pausieren.

## Selbst bauen
```bat
build.bat
```
Das Skript legt eine venv an, installiert `customtkinter`, `pystray`, `pillow` und `pyinstaller` und erzeugt `dist\RepoPilot.exe`.
RepoPilot vorher beenden, sonst ist die EXE gesperrt.

## Lizenz
[MIT](LICENSE)
