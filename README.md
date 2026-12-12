# RepoPilot – Repos auf Autopilot

`dist\RepoPilot.exe` starten. Voraussetzung: [Git für Windows](https://git-scm.com) ist installiert.

## Prinzip: Kachel → .bat → Windows-Aufgabe
Eine **Kachel** = ein Repo + **wann** es aktualisiert wird.

1. **＋ Neue Kachel bauen** → Repo-Ordner wählen (oder per GitHub-URL klonen)
2. Zeitplan wählen:
   - **Intervall**: alle 5 Min bis 12 Std, zusätzlich 1 Min nach jeder Anmeldung
   - **Täglich**: Uhrzeit + Wochentage. Verpasste Termine holt Windows nach, sobald der PC wieder an ist.
   - **Bei Anmeldung**: einmal, ca. 30 Sek. nach der Windows-Anmeldung
3. Schalter **„In Windows eintragen“** an → RepoPilot erzeugt
   - ein Skript `%APPDATA%\RepoPilot\tasks\<id>.bat` und
   - eine Windows-Aufgabe unter **Aufgabenplanung → RepoPilot**.

Ab dann führt **Windows** die .bat nach Plan aus, unsichtbar im Hintergrund.
**RepoPilot muss dafür nicht laufen**, du brauchst die App nur zum Einrichten und Anschauen.

Die .bat macht: `git fetch` → prüfen, ob es neue Commits gibt → `git pull --ff-only` → optional dein Befehl (z. B. `npm install`).
Lokale Änderungen oder abweichende Stände werden **nie** überschrieben (außer du schaltest Autostash ein).
Ergebnisse landen in `%APPDATA%\RepoPilot\activity.log`. Beim nächsten Öffnen zeigt RepoPilot sie auf den Kacheln an.

## Auf der Kachel
- ⟳ jetzt ausführen (bei eingetragenen Kacheln über die echte Windows-Aufgabe)
- 📄 zeigt die erzeugte .bat im Explorer
- ✎ bearbeiten (Aufgabe wird beim Speichern aktualisiert) · ✕ löschen (entfernt Aufgabe + .bat)

## Sonst noch
- **Ordner scannen**: Kacheln für alle Repos in einem Ordner
- **Export/Import** der Kacheln als JSON
- **Alle Aufgaben pausieren** (deaktiviert die Windows-Aufgaben) · **Aufgabenplanung öffnen**

## Neu bauen
RepoPilot vorher beenden, dann `build.bat` doppelklicken → `dist\RepoPilot.exe`
