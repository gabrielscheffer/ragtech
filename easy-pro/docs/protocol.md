# Protocolo Ragtech Easy Pro 1200VA — engenharia reversa

Documentação dos achados experimentais do protocolo proprietário do Ragtech Easy Pro 1200VA (modelo `4162` / NEP 1200 USB-TI BL), via análise de tráfego serial.

---

## Camada física

| Parâmetro | Valor |
|---|---|
| Tipo USB | CDC ACM (porta serial virtual) |
| USB Vendor ID | `0x04d8` (Microchip Technology) |
| USB Product ID | `0x000a` |
| Device | `/dev/ttyACM0` |
| Baudrate | 2560 |
| Data bits | 8 |
| Stop bits | 1 |
| Parity | None |
| Timeout | 100ms |

Outros baudrates aceitos pelo Supervise (não testados aqui): 2400, 2048.

---

## Comando de request

```
AA 04 00 80 1E 9E
```

O comando lê `0x1E` (30) registradores a partir do endereço `0x0080`; o último byte é a soma de endereço e tamanho (`00+80+1E = 9E`).

Resposta: frame de **31 bytes**: o sync `AA` seguido dos 30 registradores. Logo, o byte N (N ≥ 1) é o registrador `0x7F + N`, e o mapa oficial é o da **família 10** (`NEP/TORO/INNERGIE/ONEUP`) do [`devices.xml`](../../devices.xml).

> O segundo byte **não é cabeçalho**. É o registrador `0x80`, com opções do nobreak (bit 0 = `F_AUTOSTART`, bit 2 = `F_ICBATTERY`, bit 7 = `F_LINESENS`). Já foram vistos `0x21`, `0x61` e `0x09` no mesmo aparelho. Versões antigas do bridge descartavam frames por causa dele.

---

## Layout do frame de resposta

Frame capturado no Easy Pro 1200VA em modo OL idle:

```
aa 21 00 0c 00 00 be f3 ff 00 08 c6 d3 03 02 35 f8 00 00 01 82 c2 01 9c 19 00 d3 06 0e 00 d3
```

### Tabela de offsets

| Offset | Registrador | Nome no `devices.xml` | Métrica | Fórmula |
|---|---|---|---|---|
| 0 | — | — | Sync byte (`AA`) | constante |
| 1 | `0x80` | `F_AUTOSTART`, `F_ICBATTERY`, `F_LINESENS` | Opções do nobreak | bitfield |
| 8 | `0x87` | `V_CBATTERY` | `battery.charge` (%) | `byte * 0.393` |
| 11 | `0x8A` | `V_VBATTERY` | `battery.voltage` (V) | `byte * 0.067` |
| 12 | `0x8B` | `V_VINPUT` | `input.voltage` (V) | `byte * INPUT_FACTOR` |
| 13 | `0x8C` | `V_IOUTPUT` | Corrente de saída | exige `V_IOUTCALIB` (`0xF3`) |
| 14 | `0x8D` | `V_POUTPUT` | `ups.load` (%) | `byte` |
| 15 | `0x8E` | `V_TEMPER` | `ups.temperature` (°C) | `byte` |
| 17 | `0x90` | flags de operação | `ups.status` | bitfield |
| 18 | `0x91` | flags de falha | `ups.status` | bitfield |
| 19 | `0x92` | `F_SYNCIN` e outras | não usado | bitfield |
| 24 | `0x97` | `V_FOUTPUT` | Frequência de saída | exige `0x202` e `0x203` |
| 25 | `0x98` | `V_SHUTDOWNTIMER` | não usado | — |
| 27 | `0x9A` | `V_MODEL` | Modelo (`6` = EASY 1200 TI) | `byte` |
| 28 | `0x9B` | `V_VERSION` | Versão do firmware | `byte * 0.1` |
| 29 | `0x9C` | não mapeado | Carregando (bit 4) | empírico |
| 30 | `0x9D` | `V_VOUTPUT` | `output.voltage` (V) | `byte * OUTPUT_FACTOR` |

> **Temperatura:** até a versão 1.0.0 o bridge lia o byte 24, que é a frequência. Nos testes abaixo ele cai de 25 para 22 ao entrar em bateria e fica parado, enquanto o byte 15 sobe de 58 para 65 em 5 minutos de descarga.

### Calibração

```python
INPUT_FACTOR = 1.0664  # = 225V_real / 211_byte
```

Validado com multímetro: tomada em 225V → byte 12 = `0xd3` (211).
O fator oficial é `1.06`; o valor medido foi mantido.

```python
OUTPUT_FACTOR = 0.555  # devices.xml, modelos TI (saída 115V)
```

A etiqueta do aparelho (4162, NEP 1200s USB-TI) confirma a saída nominal de 115V; o fator em si não foi calibrado com multímetro. Os modelos M2 (saída 220V) usam `1.03`.

### Status flags

**Offset 17 (`0x90`)**

| Bit | Nome | Uso no bridge |
|---|---|---|
| 0 | `F_NOBAT` | `RB` |
| 1 | `F_OLDBAT` | `RB` |
| 2 | `F_OPCHECKUP` | — |
| 3 | `F_NOVINPUT` | — |
| 4 | `F_LOVINPUT` | — |
| 5 | `F_HIVINPUT` | — |
| 6 | `F_OPBATTERY` | `OB DISCHRG` |
| 7 | `F_HIPOUTPUT` | — |

**Offset 18 (`0x91`)**

| Bit | Nome | Uso no bridge |
|---|---|---|
| 0 | `F_LOBATTERY` | `LB` (se em bateria) |
| 1 | `F_FOVERTEMP` | — |
| 2 | `F_FENDBATTERY` | `LB` (se em bateria) |
| 3 | `F_FOVERLOAD` | — |
| 4 | `F_FABNORMALVOUT` | — |
| 5 | `F_FABNORMALVBAT` | — |
| 6 | `F_FINVERTER` | — |
| 7 | `F_FSHORTCIRCUIT` | — |

Em bateria, o offset 17 vale `0x48` (`F_NOVINPUT` + `F_OPBATTERY`), com `0x40` na primeira leitura após a queda; com rede, vale `0x00`. Conferido em queda real em 30/12/2026, em todas as leituras. As flags do offset 18 e as de bateria velha/ausente nunca foram vistas ativas neste aparelho.

Como reserva, o bridge também considera em bateria quando `input.voltage < 187V`, e `LB` quando a carga fica abaixo de 20%.

**Offset 29 (`0x9C`)** não consta no `devices.xml`. O bit 4 (`0x10`) apareceu ativo durante a carga e só é usado para `CHRG`. O bit 5 não indica bateria: em 30/12/2026 o byte ficou em `0x00` durante a queda e foi a `0x22` com a rede já de volta. Por isso não é mais usado.

---

## Sequência de validação experimental (30/04/2026)

> Temperatura e tensão de saída recalculadas a partir dos mesmos frames com o mapa oficial.

### Teste 1 — OL idle com Bitaxe Gamma (37.4W)

```
Frame: aa21000c0000bef3ff0008c8d2090935f70000018282019c1900d3060e07d1
Output:
  battery.charge: 100
  input.voltage:  224
  output.voltage: 116
  ups.temperature: 53
  ups.load: 9
  ups.status: OL
```

### Teste 2 — OB (cabo retirado da tomada)

```
Frame: aa21000c0000bef3e800f9bb060b0d3a0048000086c000a0160006060e27cf
Output:
  battery.charge: 91
  input.voltage:  6
  output.voltage: 115  (mantida pela bateria!)
  ups.temperature: 58
  ups.load: 13
  ups.status: OB DISCHRG
```

### Teste 3 — OB após 5 minutos (descarga linear)

```
Frame: aa21000c0000bef3d800f8ba060b0d4100480000c2c001a0160006060e27d0
Output:
  battery.charge: 85  (-6% em 5 min)
  input.voltage:  6
  output.voltage: 115
  ups.temperature: 65
  ups.load: 13
  ups.status: OB DISCHRG
```

### Teste 4 — OL CHRG (rede retornou com bateria <100%)

```
Frame: aa21000c0000bef3d500f6c2d40909420000000182e201a11900d5060e34d1
Output:
  battery.charge: 84
  input.voltage:  226
  output.voltage: 116
  ups.temperature: 66
  ups.load: 9
  ups.status: OL CHRG
```

---

## Estimativa de autonomia (Easy Pro 1200VA, bateria interna 12V/7Ah)

Com **37.4W de carga**: descarga de ~1.2% por minuto → **~83 minutos** de autonomia total.

Cargas maiores reduzem proporcionalmente. Estimativa para outras cargas (extrapolação linear, não testada acima de 50W):

| Carga | Autonomia estimada |
|---|---|
| 25W (OptiPlex idle + roteador) | ~120 min |
| 50W (OptiPlex em uso + roteador) | ~60 min |
| 100W | ~30 min |
| 200W | ~15 min |
| 500W (carga máxima nominal) | ~5 min |

---

## Bytes/comandos não decodificados

Há referências em outros forks a comandos adicionais:

```
A0 04 FF E0 08 8B   # "primeiro" — retorna frame com magic 12345678
FF FE 00 8E 01 8F   # "segundo" — retorna apenas 0xC2 (ACK?)
AA 04 00 F3 01 F4   # idem
```

Estes não foram explorados aqui pois `AA 04 00 80 1E 9E` já retorna todos os dados que precisamos para shutdown automático.

---

## Referências

- [`devices.xml`](https://github.com/lucianor/ragtech/blob/main/devices.xml) — XML extraído do Supervise oficial, contém famílias e fórmulas de calibração para vários modelos Ragtech.
- [Tópico HA Community](https://community.home-assistant.io/t/home-assistant-ragtech-nobreak-easy-pro-ups-monitoring/678828) — discussão original.
- [Repo do Luciano](https://github.com/lucianor/ragtech) — base do parsing em Python.
