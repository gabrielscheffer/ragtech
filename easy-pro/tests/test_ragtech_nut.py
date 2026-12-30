"""Testes do bridge com frames reais. Não precisa de nobreak nem de pyserial.

    python3 -B -m unittest discover -s easy-pro/tests
"""

import importlib.util
import logging
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

fake_serial = types.ModuleType("serial")
fake_serial.SerialException = type("SerialException", (OSError,), {})
fake_serial.Serial = object
sys.modules["serial"] = fake_serial

SRC = Path(__file__).resolve().parent.parent / "src" / "ragtech-nut.py"
spec = importlib.util.spec_from_file_location("ragtech_nut", SRC)
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)
logging.disable(logging.CRITICAL)

OL = bytes.fromhex("aa21000c0000bef3ff0008c8d2090935f70000018282019c1900d3060e07d1")
OB = bytes.fromhex("aa21000c0000bef3e800f9bb060b0d3a0048000086c000a0160006060e27cf")
OB_5MIN = bytes.fromhex("aa21000c0000bef3d800f8ba060b0d4100480000c2c001a0160006060e27d0")
OL_CHRG = bytes.fromhex("aa21000c0000bef3d500f6c2d40909420000000182e201a11900d5060e34d1")
OL_09 = bytes.fromhex("aa09000c6700bef5ff00ebc7d2060531d000000186c2009f1800d3060e00d2")


def patched(frame, **changes):
    data = bytearray(frame)
    for key, value in changes.items():
        data[int(key[1:])] = value
    return bytes(data)


def status(frame):
    return bridge.parse_frame(frame)["ups.status"]


class ParseFrame(unittest.TestCase):
    def test_status_dos_frames_capturados(self):
        self.assertEqual(status(OL), "OL")
        self.assertEqual(status(OL_09), "OL")
        self.assertEqual(status(OB), "OB DISCHRG")
        self.assertEqual(status(OB_5MIN), "OB DISCHRG")
        self.assertEqual(status(OL_CHRG), "OL CHRG")

    def test_metricas(self):
        m = bridge.parse_frame(OL_09)
        self.assertEqual(m["ups.temperature"], 49)
        self.assertEqual(m["battery.voltage"], 13.3)
        self.assertEqual(m["input.voltage"], 224)
        self.assertEqual(m["output.voltage"], 117)
        self.assertEqual(m["ups.load"], 5)

    def test_byte_1_nunca_descarta_o_frame(self):
        for value in range(256):
            self.assertEqual(status(patched(OB, b1=value)), "OB DISCHRG")

    def test_em_bateria_por_flag_ou_por_tensao(self):
        self.assertEqual(status(patched(OL, b17=0x40)), "OB DISCHRG")
        self.assertEqual(status(patched(OB, b17=0, b29=0)), "OB DISCHRG")

    def test_bateria_baixa(self):
        self.assertEqual(status(patched(OB, b8=40)), "LB OB DISCHRG")
        self.assertEqual(status(patched(OB, b18=0x01)), "LB OB DISCHRG")
        self.assertEqual(status(patched(OL, b8=40)), "OL")

    def test_frames_rejeitados(self):
        self.assertIsNone(bridge.parse_frame(b""))
        self.assertIsNone(bridge.parse_frame(OL[:30]))
        self.assertIsNone(bridge.parse_frame(OL[1:] + b"\x00"))
        self.assertIsNone(bridge.parse_frame(patched(OL, b27=0)))


class Fim(BaseException):
    pass


class Daemon(unittest.TestCase):
    """Roda run_daemon com relógio falso; cada item do roteiro é uma leitura."""

    def rodar(self, roteiro):
        historico = []
        relogio = [0.0]
        passos = iter(roteiro)

        with tempfile.TemporaryDirectory() as tmp:
            arquivo = Path(tmp) / "ragtech.dev"

            class Porta:
                def __init__(self, *_, timeout, write_timeout):
                    self.timeout = timeout

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    return False

                def reset_input_buffer(self):
                    pass

                def write(self, _):
                    pass

                def read(self, size):
                    texto = arquivo.read_text() if arquivo.exists() else None
                    historico.append((relogio[0], texto))
                    passo = next(passos, Fim)
                    if passo is Fim:
                        raise Fim
                    if isinstance(passo, Exception):
                        raise passo
                    if len(passo) < size:
                        relogio[0] += self.timeout
                    return passo[:size]

            relogio_falso = types.SimpleNamespace(
                monotonic=lambda: relogio[0],
                sleep=lambda s: relogio.__setitem__(0, relogio[0] + s),
                strftime=lambda _: "agora",
            )
            with mock.patch.object(fake_serial, "Serial", Porta), mock.patch.object(
                bridge, "time", relogio_falso
            ), self.assertRaises(Fim):
                bridge.run_daemon("porta", 2560, arquivo, 5, 10, 60)
        return historico

    def test_ciclo_leva_so_o_intervalo(self):
        historico = self.rodar([OL] * 4)
        self.assertEqual([t for t, _ in historico], [0, 5, 10, 15, 20])

    def test_frame_curto_isolado_mantem_o_arquivo(self):
        historico = self.rodar([OL, OL[:30], OL[:30], OL])
        self.assertTrue(all(texto for _, texto in historico[1:]))

    def test_sem_resposta_remove_o_arquivo_e_depois_recupera(self):
        historico = self.rodar([OL] + [b""] * 8 + [OB])
        self.assertIn("ups.status: OL", historico[1][1])
        self.assertIsNone(historico[-2][1])
        self.assertIn("ups.status: OB DISCHRG", historico[-1][1])

    def test_erro_de_serial_remove_o_arquivo(self):
        erro = fake_serial.SerialException("USB desconectado")
        historico = self.rodar([OL] + [erro] * 20)
        self.assertIsNone(historico[-1][1])

    def test_historico_registra_so_a_queda(self):
        with mock.patch.object(bridge.logging, "info") as info:
            self.rodar([OL, OB, OB_5MIN, OL_CHRG, OL])
        linhas = [c.args[0] % c.args[1:] for c in info.call_args_list][1:]
        self.assertEqual(len(linhas), 3)
        self.assertIn("BATERIA t=0s status=OB+DISCHRG carga=91% vbat=12.5V", linhas[0])
        self.assertIn("BATERIA t=5s status=OB+DISCHRG carga=85%", linhas[1])
        self.assertEqual(linhas[2], "REDE DE VOLTA após 10s em bateria")


if __name__ == "__main__":
    unittest.main()
