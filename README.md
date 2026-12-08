# IServ Elternbriefe für Home Assistant

Liest die **Elternbriefe** aus dem IServ-Schulserver und stellt sie in Home Assistant bereit:
Zähler, Rückmeldungsfristen als Kalender und ein Ereignis pro neuem Brief – z. B. um Termine
mit einer KI (`ai_task`) aus dem Text zu ziehen.

> Inoffiziell. IServ hat keine API für Eltern; die Integration meldet sich wie ein Browser an
> und liest die Seiten des Moduls. Ändert IServ die Oberfläche, kann sie ausfallen. Sie
> **liest nur** – sie beantwortet, bestätigt oder archiviert nie einen Brief.

## Funktionen

- Ein Eintrag pro IServ-Konto – **mehrere Schulen** = mehrere Einträge.
- **Mehrere Kinder** in einem Elternkonto werden automatisch erkannt (je Kind ein Gerät).
- Abruf einmal pro Stunde; jede Briefseite wird nur einmal gelesen, Briefe mit offener
  Rückmeldung bei jedem Abruf erneut (um eine inzwischen gegebene Antwort zu erkennen).
- Anhänge neuer Briefe landen im lokalen Medienordner (`/media/iserv_elternbriefe/…`), damit
  `ai_task` sie lesen kann (PDF, Bilder).

### Entitäten

| Gerät | Entität | Inhalt |
|---|---|---|
| Elternbriefe *Schule* | Sensor „Neuester Brief“ | Titel; Attribut `briefe` mit den letzten 10 Briefen |
| Elternbriefe *Schule* | Kalender „Rückmeldungsfristen“ | ganztägiger Termin am Tag jeder Frist |
| Elternbriefe *Kind* | Sensor „Ungelesene Briefe“ | Anzahl laut IServ |
| Elternbriefe *Kind* | Sensor „Offene Rückmeldungen“ | Anzahl; Attribut `briefe` (Titel, Frist, Link) |
| Elternbriefe *Kind* | Sensor „Nächste Frist“ | Zeitpunkt der nächsten offenen Rückmeldung |

### Ereignis `iserv_elternbriefe_neuer_brief`

Einmal pro neuem Brief (ein Brief an zwei Kinder zählt einmal). Beim ersten Abruf und für
Briefe, die älter als 14 Tage sind, wird kein Ereignis ausgelöst.

```yaml
schule: schule.de
brief_id: aaaa1111-…
titel: Wandertag Klasse 5
text: "Liebe Eltern, …"
absender: …
weitere_absender: …
empfaenger: Klasse 05A
versendet: "2026-12-02T11:00:00+01:00"
rueckmeldungsfrist: "2026-12-16T20:00:00+01:00"   # oder null
rueckmeldung_offen: true
kinder: ["Vorname Nachname"]
url: https://schule.de/iserv/parentletter/parent/show/…
anhaenge:
  - name: Wandertag 2026.pdf
    groesse: 220 KB
    media_content_id: media-source://media_source/local/iserv_elternbriefe/…/Wandertag_2026.pdf
    mime_type: application/pdf
```

## Installation

1. Marketplace (HACS) → Benutzerdefinierte Repositories → dieses Repository, Typ
   *Integration* → installieren → Home Assistant neu starten.
2. *Einstellungen → Geräte & Dienste → Integration hinzufügen → IServ Elternbriefe*.
3. IServ-Adresse (z. B. `https://schule.de`), Benutzername (bei Elternkonten die E-Mail-Adresse) und Passwort des Elternkontos.

Zwei-Faktor-Anmeldung wird nicht unterstützt. Das Passwort speichert Home Assistant wie bei
allen Integrationen in seinem internen Speicher.

## Beispiel: Termine per KI in einen Kalender

Voraussetzung: eine KI-Integration mit AI-Task-Entität (z. B. Anthropic) und ein lokaler
Kalender (*Helfer → Lokaler Kalender*, hier `calendar.schule`).

```yaml
automation:
  - id: elternbrief_auswerten
    alias: Elternbrief auswerten
    mode: queued
    triggers:
      - trigger: event
        event_type: iserv_elternbriefe_neuer_brief
    actions:
      - action: ai_task.generate_data
        data:
          entity_id: ai_task.claude_ai_task  # eigene AI-Task-Entität
          task_name: Elternbrief
          instructions: >-
            Lies den Elternbrief und die Anhänge. Liste alle Termine, Fristen und Dinge auf,
            die Eltern tun, mitgeben oder bezahlen müssen. Rechne relative Angaben
            („nächsten Freitag“) ab dem Versanddatum {{ trigger.event.data.versendet }} um.
            Erfinde nichts; ohne Termin eine leere Liste.

            Titel: {{ trigger.event.data.titel }}
            {{ trigger.event.data.text }}
          structure:
            zusammenfassung:
              description: Kurzfassung in höchstens zwei Sätzen
              required: true
              selector:
                text:
            termine:
              description: Termine und Fristen aus dem Brief
              selector:
                object:
                  multiple: true
                  fields:
                    datum:
                      required: true
                      selector:
                        date:
                    uhrzeit:
                      selector:
                        time:
                    art:
                      required: true
                      selector:
                        select:
                          options: [termin, frist, mitbringen, geld]
                    beschreibung:
                      required: true
                      selector:
                        text:
          attachments: >-
            {% set ns = namespace(liste=[]) %}
            {% for a in trigger.event.data.anhaenge if a.media_content_id %}
              {% set ns.liste = ns.liste + [{'media_content_id': a.media_content_id,
                                              'media_type': a.mime_type}] %}
            {% endfor %}
            {{ ns.liste }}
        response_variable: ergebnis
      - repeat:
          for_each: "{{ ergebnis.data.termine | default([], true) }}"
          sequence:
            - action: calendar.create_event
              target:
                entity_id: calendar.schule
              data:
                summary: "{{ repeat.item.beschreibung }}"
                description: "{{ trigger.event.data.titel }} – {{ trigger.event.data.url }}"
                start_date: "{{ repeat.item.datum }}"
                end_date: "{{ (as_datetime(repeat.item.datum) + timedelta(days=1)).date() }}"
```

Das Modell kann sich irren – jeder Termin verweist deshalb auf den Brief.

**Datenschutz:** Mit einem Cloud-Modell gehen Brieftext und Anhänge an den Anbieter. Nur über
die API nutzen (keine Verwendung zum Training) und die Nutzungsordnung der Schule beachten.

## Entwicklung

```bash
python3.14 -m venv .venv && .venv/bin/pip install -r requirements_test.txt
.venv/bin/ruff check custom_components tests && .venv/bin/ruff format --check custom_components tests
.venv/bin/pytest --cov=custom_components/iserv_elternbriefe --cov-branch
```

Die Testseiten in `tests/fixtures` sind erfunden und bilden nur den Aufbau der echten Seiten
nach. Nie echte HAR-Aufzeichnungen einchecken (Sitzungs-Cookies, Briefinhalte).
