#!/usr/bin/env python3
"""
Ragtech Easy Pro 1200VA → NUT bridge

Lê o nobreak Ragtech Easy Pro via serial CDC ACM e escreve as métricas
em formato compatível com o driver `dummy-ups` do NUT.

Modelo testado: Easy Pro 1200VA USB-TI BL (código 4162)
Protocolo: proprietário Ragtech via /dev/ttyACM0 a 2560 baud
Calibrações: validadas experimentalmente em 30/04/2026

O request lê 30 registradores a partir do endereço 0x80, então o byte N do frame
(N >= 1) é o registrador 0x7F + N. Mapa oficial: família 10 do devices.xml.

    byte  8 (0x87) → battery.charge   (byte * 0.393)
    byte 11 (0x8A) → battery.voltage  (byte * 0.067)
    byte 12 (0x8B) → input.voltage    (byte * INPUT_FACTOR)
    byte 14 (0x8D) → ups.load         (%)
    byte 15 (0x8E) → ups.temperature  (°C)
    byte 17 (0x90) → flags: em bateria, bateria velha/ausente
    byte 18 (0x91) → flags: bateria baixa, fim de bateria
    byte 27 (0x9A) → modelo           (6 = EASY 1200 TI)
    byte 29 (0x9C) → carregando       (bit 4; empírico, fora do devices.xml)
    byte 30 (0x9D) → output.voltage   (byte * OUTPUT_FACTOR)

O byte 1 (0x80) NÃO é cabeçalho: são opções do nobreak e o valor muda sozinho.

Referências:
  - https://github.com/lucianor/ragtech (decoder XML oficial)
  - Comunidade HA: post #41 (Concurser) e #44
"""

import argparse
import logging
import os
import signal
import sys
import time
from pathlib import Path

import serial

# ---------- Configuração padrão ----------
DEFAULT_PORT = "/dev/ups0"  # symlink criado por udev
DEFAULT_BAUD = 2560
DEFAULT_DATA_FILE = "/var/lib/nut/ragtech.dev"
DEFAULT_INTERVAL = 5  # segundos entre leituras
DEFAULT_TIMEOUT = 10  # teto; a leitura retorna assim que o frame chega
# Sem leitura válida por este tempo, o arquivo é apagado. O dummy-ups não olha a
# idade do arquivo: sem isso ele repetiria o último "OL" durante uma queda.
DEFAULT_STALE_AFTER = 60

FRAME_LEN = 31

# Calibração Easy Pro 1200VA @ 220V
# Validado: byte 211 → 225V real (multímetro)
INPUT_FACTOR = 1.0664
INPUT_NOMINAL = 220
# Fator do devices.xml para o modelo TI; a etiqueta do aparelho confirma saída 115V.
OUTPUT_FACTOR = 0.555
OUTPUT_NOMINAL = 115
BATTERY_VOLTAGE_FACTOR = 0.067
BATTERY_VOLTAGE_NOMINAL = 12
# Abaixo de 85% da nominal = sem rede. Reserva para o caso de F_OPBATTERY falhar.
LOW_INPUT_THRESHOLD = INPUT_NOMINAL * 0.85  # 187V

# Comando de request do protocolo
REQUEST_COMMAND = bytes.fromhex("AA0400801E9E")

# Modelo esperado (byte 27). Serve para rejeitar frame desalinhado ou outro nobreak.
EXPECTED_MODEL = 6  # EASY 1200 TI

# Flags do byte 17 (registrador 0x90)
F_NOBAT = 0x01
F_OLDBAT = 0x02
F_OPBATTERY = 0x40
# Flags do byte 18 (registrador 0x91)
F_LOBATTERY = 0x01
F_FENDBATTERY = 0x04
# Flag do byte 29 (registrador 0x9C, fora do devices.xml)
FLAG_CHARGING = 0x10

LOW_BATTERY_THRESHOLD = 20


def parse_frame(data: bytes) -> dict | None:
    """Decodifica um frame de 31 bytes do Ragtech Easy Pro."""
    logging.debug("Frame bruto (%d bytes): %s", len(data), data.hex())
    if len(data) < FRAME_LEN:
        logging.warning("Frame curto demais: %d bytes", len(data))
        return None

    if data[0] != 0xAA:
        logging.warning("Sync byte inválido: 0x%02x", data[0])
        return None

    if data[27] != EXPECTED_MODEL:
        logging.warning(
            "Modelo %d inesperado (esperado %d) — frame ignorado: %s",
            data[27],
            EXPECTED_MODEL,
            data.hex(),
        )
        return None

    battery_charge = max(0, min(100, round(data[8] * 0.393)))
    input_voltage = round(data[12] * INPUT_FACTOR)
    op_flags = data[17]
    fail_flags = data[18]

    on_battery = bool(op_flags & F_OPBATTERY) or input_voltage < LOW_INPUT_THRESHOLD
    low_battery = battery_charge < LOW_BATTERY_THRESHOLD or bool(
        fail_flags & (F_LOBATTERY | F_FENDBATTERY)
    )

    # Status NUT-style
    status_parts = []
    if op_flags & (F_NOBAT | F_OLDBAT):
        status_parts.append("RB")
    if on_battery:
        if low_battery:
            status_parts.append("LB")
        status_parts += ["OB", "DISCHRG"]
    else:
        status_parts.append("OL")
        if data[29] & FLAG_CHARGING:
            status_parts.append("CHRG")

    return {
        "battery.charge": battery_charge,
        "battery.charge.low": LOW_BATTERY_THRESHOLD,
        "battery.voltage": round(data[11] * BATTERY_VOLTAGE_FACTOR, 1),
        "battery.voltage.nominal": BATTERY_VOLTAGE_NOMINAL,
        "input.voltage": input_voltage,
        "input.voltage.nominal": INPUT_NOMINAL,
        "output.voltage": round(data[30] * OUTPUT_FACTOR),
        "output.voltage.nominal": OUTPUT_NOMINAL,
        "ups.temperature": data[15],
        "ups.load": data[14],
        "ups.status": " ".join(status_parts),
        "ups.mfr": "Ragtech",
        "ups.model": "Easy Pro 1200VA",
        "device.mfr": "Ragtech",
        "device.model": "NEP 1200 USB-TI BL (4162)",
        "driver.name": "ragtech-nut.py",
        "driver.version": "1.2.0",
        "_raw.frame": data.hex(),
    }


def write_data_file(metrics: dict, path: Path) -> None:
    """Escreve métricas no formato esperado pelo driver dummy-ups do NUT.

    Formato: uma chave: valor por linha. Comentários com '#'.
    Linhas iniciando com '_' (debug) são prefixadas com '#'.
    """
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w") as f:
        f.write("# Ragtech Easy Pro 1200VA — gerado automaticamente\n")
        f.write(f"# Atualizado em: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        for k, v in metrics.items():
            if k.startswith("_"):
                f.write(f"# {k}: {v}\n")
            else:
                f.write(f"{k}: {v}\n")
    os.replace(tmp, path)  # atomic


def read_once(ser: serial.Serial) -> bytes:
    """Envia request e lê a resposta; retorna assim que o frame completo chega."""
    ser.reset_input_buffer()
    ser.write(REQUEST_COMMAND)
    return ser.read(FRAME_LEN)


def run_daemon(
    port: str, baud: int, data_file: Path, interval: int, timeout: int, stale_after: int
) -> None:
    """Loop principal: lê o nobreak periodicamente e atualiza o arquivo."""
    logging.info(
        "Iniciando daemon: port=%s baud=%d data_file=%s interval=%ds stale_after=%ds",
        port,
        baud,
        data_file,
        interval,
        stale_after,
    )

    last_ok = time.monotonic()
    stale = False
    battery_since = None

    while True:
        try:
            with serial.Serial(port, baud, timeout=timeout, write_timeout=timeout) as ser:
                while True:
                    metrics = parse_frame(read_once(ser))
                    if metrics:
                        write_data_file(metrics, data_file)
                        last_ok = time.monotonic()
                        if stale:
                            logging.info("Comunicação com o nobreak restaurada")
                            stale = False

                        # Histórico da descarga: fica no journal e o script de
                        # shutdown copia para /var/log/nut-quedas.
                        if "OB" in metrics["ups.status"].split():
                            if battery_since is None:
                                battery_since = last_ok
                            logging.info(
                                "BATERIA t=%ds status=%s carga=%d%% vbat=%.1fV vin=%dV "
                                "vout=%dV temp=%dC load=%d%% frame=%s",
                                last_ok - battery_since,
                                metrics["ups.status"].replace(" ", "+"),
                                metrics["battery.charge"],
                                metrics["battery.voltage"],
                                metrics["input.voltage"],
                                metrics["output.voltage"],
                                metrics["ups.temperature"],
                                metrics["ups.load"],
                                metrics["_raw.frame"],
                            )
                        elif battery_since is not None:
                            logging.info(
                                "REDE DE VOLTA após %ds em bateria", last_ok - battery_since
                            )
                            battery_since = None
                    elif time.monotonic() - last_ok > stale_after:
                        break  # reabre a porta; o descarte do arquivo é feito abaixo
                    time.sleep(interval)
        except Exception as e:  # serial, permissão, disco: nada disso pode matar o daemon
            if not stale:
                logging.error("Falha na leitura: %s — tentando de novo", e)

        if not stale and time.monotonic() - last_ok > stale_after:
            logging.error(
                "Sem leitura válida há mais de %ds — removendo %s para o NUT "
                "acusar perda de comunicação",
                stale_after,
                data_file,
            )
            data_file.unlink(missing_ok=True)
            stale = True
        time.sleep(interval)


def run_once(port: str, baud: int, data_file: Path, timeout: int) -> int:
    """Modo one-shot — útil para teste manual ou cron."""
    try:
        with serial.Serial(port, baud, timeout=timeout) as ser:
            response = read_once(ser)
            metrics = parse_frame(response)
            if not metrics:
                print("ERRO: frame inválido", file=sys.stderr)
                print(f"Recebido ({len(response)} bytes): {response.hex()}", file=sys.stderr)
                return 1
            write_data_file(metrics, data_file)
            print("✅ Métricas escritas em", data_file)
            for k, v in metrics.items():
                if not k.startswith("_"):
                    print(f"  {k}: {v}")
            return 0
    except Exception as e:
        print(f"❌ Erro: {e}", file=sys.stderr)
        return 2


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Bridge Ragtech Easy Pro → NUT dummy-ups",
    )
    parser.add_argument("--port", default=DEFAULT_PORT, help=f"porta serial (padrão: {DEFAULT_PORT})")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    parser.add_argument(
        "--data-file",
        type=Path,
        default=Path(DEFAULT_DATA_FILE),
        help=f"arquivo de saída (padrão: {DEFAULT_DATA_FILE})",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=DEFAULT_INTERVAL,
        help="intervalo entre leituras em modo daemon (padrão: 5s)",
    )
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    parser.add_argument(
        "--stale-after",
        type=int,
        default=DEFAULT_STALE_AFTER,
        help="segundos sem leitura válida até apagar o arquivo (padrão: 60)",
    )
    parser.add_argument("--once", action="store_true", help="executa uma única leitura e sai")
    parser.add_argument("--debug", action="store_true", help="logs verbosos")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Garante diretório do arquivo de dados
    args.data_file.parent.mkdir(parents=True, exist_ok=True)

    # SIGTERM cleanly
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    if args.once:
        return run_once(args.port, args.baud, args.data_file, args.timeout)
    else:
        run_daemon(
            args.port,
            args.baud,
            args.data_file,
            args.interval,
            args.timeout,
            args.stale_after,
        )
        return 0


if __name__ == "__main__":
    sys.exit(main())
