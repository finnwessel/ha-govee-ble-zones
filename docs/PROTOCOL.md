# Govee H1771 (Wallwash Table Lamp) – BLE-Protokoll

Quelle: HCI-Snoop-Mitschnitt der Govee-Home-App (nur BLE, ohne WLAN/Cloud), entschlüsselt und gegen die
Aktionsprotokolle abgeglichen: **656 von 656 Frames** mit gültigem GCM-Tag und gültiger XOR-Prüfsumme.

Die Verschlüsselung („v2“) ist von der Community bereits dokumentiert
(Fredde87/ha-govee-led-ble `PROTOCOL.md`, `COMMANDS.md`; teh-hippo/ha-govee-led-ble Issue #257, #551).
Dieses Dokument enthält, was am H1771-Mitschnitt **selbst verifiziert** wurde.

## Zonen (Segmentmaske)
Die App zeigt 4 Segmente. Gemessene Bits der Segmentmaske (16 Bit, little-endian im Paket):

| Maske | Segment in der App |
|---|---|
| `0x01` | Wandflutlicht, **unterer** Balken (3. von oben) |
| `0x02` | Wandflutlicht, mittlerer Balken |
| `0x04` | Wandflutlicht, **oberer** Balken (1. von oben) |
| `0x08` | Nachtlicht (rund) |
| `0x0f` | alle 4 („Ganze“) |

**Physisch bestätigt** (Gegenprobe per bleak vom Laptop, Beobachtung am Gerät): `0x04` = oben, `0x02` = Mitte, `0x01` = unten, `0x08` = Nachtlicht; Einzelzonen-Farbe, Zonenhelligkeit und „alles“ wirken wie erwartet.

## GATT
Service `00010203-0405-0607-0809-0a0b0c0d1910`:

| Characteristic | Handle (H1771) | Eigenschaften | Verwendung |
|---|---|---|---|
| `…0d2b10` | 0x12 (CCCD 0x13) | read, notify | Antworten der Lampe |
| `…0d2b11` | 0x16 | write / write-no-resp | Befehle der App |
| `…0d2b12` | 0x1a | read | Verschlüsselungsversion (liest hier nur Nullen; die App ignoriert es) |

Zusätzlich ein Telink-OTA-Service `02f00000-…-fe00` (nicht benötigt). Die Notifications sind 36 Byte lang, die Lampe nutzt eine MTU von 512.

## Verschlüsselung (v2, AES-128-GCM, **12-Byte-Tag**)
Konstanten stammen aus der Govee-App und sind in der Community-Doku veröffentlicht (identisch bei allen Geräten):

- `K_HS`  = `FC03783C7C42CB83E202A1643648AFF6`
- `K_DEV` = `AE028B630BAE6ECC4BFF1B249E22F955`

### Handshake
Anfrage (App → `2b11`), 36 Byte:
`E7 11 01 | IV(12) | taglen=0x0C | GCM(K_HS, nonce=IV, AAD=frame[0:16], plaintext = client_ivKey(8))` + 12 Byte Tag

Antwort (Lampe → `2b10`), 46 Byte:
`E7 11 00 | IV(12) | GCM(K_HS, nonce=IV, AAD=frame[0:15])`, Klartext 19 Byte:
`device_ivKey(8) | SKU(5, "H1771") | MAC(6, Bytes in Funkreihenfolge)`

Geräteschlüssel: `deviceKey = AES-128-ECB-Encrypt(K_DEV, SKU ‖ MAC, mit Nullen auf 16 Byte aufgefüllt)`

### Datenframes (beide Richtungen, 36 Byte)
`counter(4, big-endian) | AES-GCM(deviceKey, nonce = ivKey(8) ‖ counter(4), AAD = counter)(20 Byte) | Tag(12)`

- App → Lampe verwendet `client_ivKey`, Lampe → App `device_ivKey`.
- Zähler je Richtung pro Verbindung, aufsteigend.
- Klartext ist immer ein 20-Byte-Frame: `[0]` Header, `[1]` Befehl, `[2..18]` Nutzdaten, `[19]` XOR der Bytes 0..18.
  Header: `0x33` setzen, `0xAA` abfragen, `0xEE` von der Lampe gepusht, `0xA3` Mehrpaket-Upload, `0xAC`/`0xAB` Infoabfragen.
- Antwort auf einen `0x33`-Befehl: `0x33`, gleiche Befehlsbyte, `payload[0] = 0x00` = OK.

### Keep-Alive
Etwa alle **2 s** sendet die App `AA 00 …` (nur Prüfsumme `AA`) und die Lampe antwortet identisch. Ohne Datenverkehr kann die Verbindung früh abreißen.

## Befehle (Klartext, Hex)
Alle Frames werden auf 20 Byte mit `00` aufgefüllt und mit XOR-Byte abgeschlossen.

| Funktion | Frame (ohne Auffüllung / Prüfsumme) | Beispiel (verifiziert) |
|---|---|---|
| Ein / Aus | `33 01 <00\|01>` | aus: `33 01 00`, an: `33 01 01` |
| Gesamthelligkeit | `33 04 <0..100>` | 11 % → `33 04 0b`, 51 % → `33 04 33`, 100 % → `33 04 64` |
| Farbe RGB | `33 05 15 01 RR GG BB 00 00 00 00 00 <mask_lo> <mask_hi>` | alle rot: `33 05 15 01 ff 00 00 00 00 00 00 00 0f 00` |
| Weiß / Farbtemperatur | `33 05 15 01 FF FF FF <K_hi> <K_lo> R2 G2 B2 <mask_lo> <mask_hi>` | 1000 K: `… ff ff ff 03 e8 ff 33 00 0f 00`; 5500 K: `… 15 7c ff ee de 0f 00`; 10000 K: `… 27 10 cf da ff 0f 00` |
| Helligkeit je Zone | `33 05 15 02 <0..100> <mask_lo> <mask_hi>` | Nachtlicht 61 %: `33 05 15 02 3d 08 00` |
| Szene | Upload `A3 …` (3–4 Pakete), dann `33 05 04 <id_lo> <id_hi>` | „Feuer“: `33 05 04 07 82 …` (siehe unten) |

- Bei Farbtemperatur ist das erste RGB `FFFFFF`, die Kelvinzahl **big-endian**, und das zweite RGB (`R2 G2 B2`) die von der App berechnete Näherungsfarbe der Temperatur. Bereich 1000–10000 K.
- Segmentmaske: 16 Bit, **little-endian** (Bit0 = unterer Balken … siehe Tabelle oben).
- Die einzelne Zonen-Farbe nutzt dasselbe Format wie „Ganze“, nur mit anderer Maske:
  oberer Balken rot `…ff 00 00 00 00 00 00 00 04 00`, mittlerer grün `…00 ff 00 … 02 00`, unterer blau `…00 00 ff … 01 00`, Nachtlicht gelb `…ff ff 00 … 08 00`.
- Der gesamte Befehl `33 05 15 …` wird mit `33 05 00 …` quittiert.

### Szene „Feuer“ (eine App-Szene)
Mehrpaket-Upload (`A3`), quittiert mit `A3 02 00 …`:
```
a3 00 01 04 02 02 1a 00 00 00 01 00 01 7f 32 03 ce 14 14 3c
a3 01 00 c9 14 01 ff 1e 00 00 00 80 00 00 80 00 1d 30 02 b0
a3 02 02 01 00 01 ff 06 01 ce 14 14 00 80 14 02 ff 7f 00 83
a3 ff ff 00 00 00 00 80 00 00 80 00 00 00 00 00 00 00 00 a3
```
Danach `33 05 04 07 82 00 …` (Szenen-ID little-endian: Bytes `07 82` = `0x8207`). Die Pakete oben sind die rohen Frames mit Prüfsumme; die Szenen-Datenbank der App ist hier nicht entschlüsselt.

### Verbindungsaufbau der App (nicht für die Steuerung erforderlich)
Direkt nach dem Handshake sendet die App einmalig `33 09 14 …` (Uhrzeit setzen), `AC 03 04 …` (Geräteinfo, Antwort in `AC 00 … AC FF`) und `AB 03 …`. Danach beginnt der Keep-Alive. Ob die Lampe ohne diese Frames Befehle annimmt, ist in der Gegenprobe zu prüfen.

### Status / Pushes
- `EE 30 01 <on> …` kommt von der Lampe bei Ein/Aus (App-Zustand).
- Eine allgemeine Statusabfrage der H1771 wurde in diesem Mitschnitt nicht beobachtet (die Community-Doku nennt `AA 05 15 …`, `AA A5 <page>` und `AA AE 01`).

## Offen
- Gegenprobe vom Pi mit dem HA-Bluetooth-Stack (Laptop-Gegenprobe ist bestanden).
- Zonen-Weiß/Farbtemperatur je Zone und Status-Rückmeldungen (Abfragen).
