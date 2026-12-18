# Govee BLE Zones

Die **Govee H1771** (Wallwash-Tischlampe) in Home Assistant mit allen Lichtzonen einzeln, lokal per Bluetooth, ohne Cloud und ohne WLAN-Anbindung der Lampe.

Die Matter-Einbindung der Lampe liefert nur ein einziges Licht. Diese Integration spricht das BLE-Protokoll der Govee-App und steuert die vier Zonen getrennt. Matter kann parallel bestehen bleiben.

## Entitäten

Pro Lampe eine `light`-Entität je Zone plus eine für die ganze Lampe. Beispiel bei dem Gerätenamen „Govee Living Room“:

| Entität | Zone |
|---|---|
| `light.govee_living_room_wall_top` | Wandflutlicht, oberer Balken |
| `light.govee_living_room_wall_middle` | Wandflutlicht, mittlerer Balken |
| `light.govee_living_room_wall_bottom` | Wandflutlicht, unterer Balken |
| `light.govee_living_room_night_light` | Nachtlicht (rund) |
| `light.govee_living_room_all` | ganze Lampe |

- **Zonen:** RGB, Farbtemperatur (1000–10000 K) und eigene Helligkeit. „Aus“ dunkelt nur diese Zone ab und merkt sich Farbe und Helligkeit, „An“ stellt sie wieder her. Schaltest du eine Zone ein, während die Lampe aus ist, wird die Lampe eingeschaltet.
- **Gesamt:** Ein/Aus der Lampe, Gesamthelligkeit und eine Farbe oder Farbtemperatur für alle Zonen. Die Zonenhelligkeit ist relativ dazu.
- Die IDs sind englisch, die Namen in der Oberfläche deutsch (oder englisch, je nach Sprache).


## Ambilight: Farbe am Nachtlicht, Verlauf an der Wand

Das Licht `light.<name>_ambilight` nimmt eine Farbe wie jede andere Lampe, zum Beispiel von einem Ambilight, dem diese Lampe folgt (siehe [Ambilight Follow](https://github.com/finnwessel/ha-ambilight-follow)):

- **Nachtlicht:** genau die Farbe.
- **Wand (oben, Mitte, unten):** ein passender Verlauf, der aus der Farbe berechnet wird. Die Mitte behält die Farbe.
- **Helligkeit und Ein/Aus:** gelten für die ganze Lampe.
- Bei einem **Weißton** läuft der Verlauf in Kelvin: oben kühler, unten wärmer.

Zwei Einstellungen am Gerät bestimmen den Verlauf, eine Änderung wird sofort angewendet:

| Entität | Werte |
|---|---|
| `select.<name>_gradient` | **Himmel und Boden** (oben Richtung Violett, unten Richtung Bernstein), **Analog** (benachbarte Farbtöne), **Abstufung** (derselbe Farbton, oben heller, unten tiefer), **Gleich** (alle Zonen wie das Nachtlicht) |
| `number.<name>_gradient_strength` | 0–60. 0 = alle Wand-Zonen wie das Nachtlicht |

## Wie die Verbindung funktioniert

- Die Integration verbindet sich **nur bei Bedarf** und gibt die Lampe nach etwa 30 s ohne Befehl wieder frei. Danach kann die Govee-App sie wieder nutzen. Die Lampe erlaubt nur **eine** Bluetooth-Verbindung gleichzeitig: Solange die App verbunden ist, sind die Entitäten nicht erreichbar.
- **Befehle kommen sicher an:** Ein Befehl ändert zuerst den gewünschten Zustand, die Entität zeigt ihn sofort. Im Hintergrund wird gesendet, was sich von der Lampe unterscheidet. Nach einer halben Sekunde ohne neue Befehle liest die Integration die Lampe zurück und sendet erneut, was nicht angekommen ist. Schnelle Wechsel (An/Aus, Fades, gezogene Regler) enden so immer im zuletzt gewünschten Zustand, auch wenn die Lampe einzelne Befehle verschluckt. Zwischenwerte werden dabei übersprungen.
- Gelingt das nach drei Versuchen nicht, steht eine Warnung im Log, und die Entitäten zeigen den echten Zustand der Lampe. Ein Dienstaufruf meldet Bluetooth-Fehler deshalb nicht selbst, er kehrt sofort zurück.
- Beim Verbinden wird der Zustand (An/Aus, Helligkeit, Zonenfarben) aus der Lampe gelesen. Änderungen über die App oder andere Wege zwischen zwei Verbindungen werden erst beim nächsten Verbinden sichtbar.
- Bluetooth läuft über den Home-Assistant-Bluetooth-Stack, also auch über ESPHome-Bluetooth-Proxys. Das Protokoll ist verschlüsselt (AES-GCM), siehe [docs/PROTOCOL.md](docs/PROTOCOL.md).

## Nicht enthalten

Szenen, Musikmodus und DIY der Govee-App. Sie werden dort aus einer Datenbank geladen und als Mehrpaket-Upload übertragen. Dafür bleibt die App oder die Matter-Anbindung zuständig.

## Installation

HACS → Benutzerdefinierte Repositories → dieses Repo (Typ Integration) → installieren → neu starten. Die Lampe wird per Bluetooth erkannt (*Einstellungen → Geräte & Dienste*). Alternativ *Integration hinzufügen → Govee BLE Zones*. Vorher die Govee-App schließen, sonst ist die Lampe nicht sichtbar.

Der Gerätename bestimmt die Entity-IDs (z. B. „Govee Living Room“ → `light.govee_living_room_wall_top`).

## Entwicklung

```bash
pip install -r requirements_test.txt aiousbwatcher bluetooth-adapters bluetooth-auto-recovery \
    bluetooth-data-tools dbus-fast serialx
pytest
```

Die Logik für das Protokoll liegt in `protocol.py` (reines Python, ohne Home Assistant), die Verbindung in `device.py`. Die Tests simulieren eine Lampe mit echter Verschlüsselung (`tests/fake_lamp.py`).

Das Protokoll baut auf der Arbeit der Community auf, insbesondere auf [Fredde87/ha-govee-led-ble](https://github.com/Fredde87/ha-govee-led-ble) und [teh-hippo/ha-govee-led-ble](https://github.com/teh-hippo/ha-govee-led-ble), und wurde an einer H1771 verifiziert.

## Haftung

Inoffiziell und nicht mit Govee verbunden. Die Protokollkonstanten stammen aus der öffentlichen Community-Dokumentation. Benutzung auf eigene Verantwortung.
