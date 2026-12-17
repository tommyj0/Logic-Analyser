"""Tests for decode.py on synthetic captures.

Run from the repository root:
    python3 -m unittest discover -s host/tests -v
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import decode  # noqa: E402
import synth   # noqa: E402


class CaptureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def capture(self, wave, rate, ext="vcd", tail=20e-6):
        path = os.path.join(self.tmp.name, f"cap.{ext}")
        synth.write(path, wave.sample(rate, tail), rate)
        return decode.load(path)

    def assertRate(self, measured, expected, tol=0.02):
        self.assertIsNotNone(measured)
        self.assertLess(abs(measured - expected) / expected, tol,
                        f"measured {measured:.1f}, expected {expected:.1f}")


class LoadTest(CaptureTest):
    def test_vcd_and_csv_agree(self):
        w = synth.uart([b"abc"], baud=100e3)
        a = self.capture(w, 2e6, "vcd")
        b = self.capture(w, 2e6, "csv")
        self.assertAlmostEqual(a.period, 0.5e-6, places=12)
        self.assertAlmostEqual(b.period, 0.5e-6, places=12)
        sa, sb = a.channel("0"), b.channel("ch0")
        self.assertEqual(sa.values, sb.values)
        for ta, tb in zip(sa.times, sb.times):
            self.assertAlmostEqual(ta, tb, places=12)

    def test_unknown_channel(self):
        cap = self.capture(synth.uart([b"x"]), 2e6)
        with self.assertRaises(SystemExit):
            cap.channel("sda")


class SpiTest(CaptureTest):
    MOSI = [[0x9F, 0x00, 0x00, 0x00], [0x03, 0x12, 0x34, 0x56, 0x00]]
    MISO = [[0xFF, 0xEF, 0x40, 0x18], [0xFF, 0xFF, 0xFF, 0xFF, 0xA5]]

    def decode(self, cap, **kw):
        return decode.decode_spi(cap, cap.channel("0"), cap.channel("1"),
                                 cap.channel("2"), kw.pop("cs", cap.channel("3")), **kw)

    def words(self, res, key):
        return [[w[key] for w in f["words"]] for f in res["frames"]]

    def test_all_modes(self):
        for mode in range(4):
            with self.subTest(mode=mode):
                w = synth.spi(self.MOSI, self.MISO, freq=1e6, mode=mode)
                res = self.decode(self.capture(w, 10e6), mode=mode)
                self.assertEqual(self.words(res, "mosi"), self.MOSI)
                self.assertEqual(self.words(res, "miso"), self.MISO)
                self.assertRate(res["sck_hz"], 1e6)
                self.assertEqual(res["warnings"], [])

    def test_cpol_from_idle_level(self):
        w = synth.spi(self.MOSI, self.MISO, freq=1e6, mode=2)
        res = self.decode(self.capture(w, 10e6))
        self.assertEqual(res["mode"], 2)
        self.assertEqual(self.words(res, "mosi"), self.MOSI)

    def test_fast_clock_coarse_sampling(self):
        # 2.5 MHz SCK at 25 MS/s: 10 samples per clock
        w = synth.spi(self.MOSI, self.MISO, freq=2.5e6)
        res = self.decode(self.capture(w, 25e6))
        self.assertEqual(self.words(res, "miso"), self.MISO)
        self.assertRate(res["sck_hz"], 2.5e6)

    def test_non_integer_samples_per_clock(self):
        w = synth.spi(self.MOSI, self.MISO, freq=3e6)
        res = self.decode(self.capture(w, 20e6))
        self.assertEqual(self.words(res, "mosi"), self.MOSI)
        self.assertRate(res["sck_hz"], 3e6)

    def test_no_cs_lsb_first_16_bit(self):
        frames = [[0x1234, 0xBEEF], [0x0001]]
        w = synth.spi(frames, freq=500e3, bits=16, lsb_first=True, use_cs=False,
                      frame_gap=20e-6)
        res = self.decode(self.capture(w, 10e6, "csv"), cs=None, bits=16,
                          lsb_first=True)
        self.assertEqual(self.words(res, "mosi"), frames)
        self.assertRate(res["sck_hz"], 500e3)

    def test_partial_word_warns(self):
        w = synth.spi([[0xAB]], freq=1e6, bits=8)
        res = self.decode(self.capture(w, 10e6), bits=12)
        self.assertEqual(res["frames"][0]["words"][0]["partial_bits"], 8)
        self.assertTrue(res["warnings"])

    def test_undersampling_warns(self):
        w = synth.spi(self.MOSI, freq=1e6)
        res = self.decode(self.capture(w, 3e6))
        self.assertTrue(any("sample rate" in m for m in res["warnings"]))


class I2cTest(CaptureTest):
    TRANSACTIONS = [
        [(0x50, False, [0x00, 0x10], False), (0x50, True, [0xAB, 0xCD], True)],
        [(0x3C, False, [0x80, 0xAF, 0x00], False)],
        [(None, False, [], False)],                      # address NACK
    ]

    def decode(self, cap):
        return decode.decode_i2c(cap, cap.channel("0"), cap.channel("1"))

    def check(self, res):
        tr = res["transactions"]
        self.assertEqual(len(tr), 3)
        s0, s1 = tr[0]["segments"]
        self.assertEqual((s0["address"], s0["read"], s0["data"]), (0x50, False, [0x00, 0x10]))
        self.assertEqual((s1["address"], s1["read"], s1["data"]), (0x50, True, [0xAB, 0xCD]))
        self.assertTrue(s1["repeated"])
        self.assertEqual(s1["acks"], [True, False])
        self.assertEqual(tr[1]["segments"][0]["data"], [0x80, 0xAF, 0x00])
        nack = tr[2]["segments"][0]
        self.assertEqual((nack["address"], nack["addr_ack"]), (0x7F, False))
        self.assertEqual(res["warnings"], [])

    def test_standard_mode(self):
        w = synth.i2c(self.TRANSACTIONS, freq=100e3)
        res = self.decode(self.capture(w, 10e6))
        self.check(res)
        self.assertRate(res["scl_hz"], 100e3)

    def test_fast_mode(self):
        w = synth.i2c(self.TRANSACTIONS, freq=400e3)
        res = self.decode(self.capture(w, 4e6))
        self.check(res)
        self.assertRate(res["scl_hz"], 400e3)

    def test_fast_mode_plus_csv(self):
        w = synth.i2c(self.TRANSACTIONS, freq=1e6)
        res = self.decode(self.capture(w, 25e6, "csv"))
        self.check(res)
        self.assertRate(res["scl_hz"], 1e6)

    def test_clock_stretching_keeps_rate(self):
        w = synth.i2c(self.TRANSACTIONS, freq=100e3, stretch=20e-6)
        res = self.decode(self.capture(w, 10e6))
        self.check(res)
        self.assertRate(res["scl_hz"], 100e3)

    def test_ten_bit_address(self):
        hi, lo = 0x2, 0x5A
        first = 0b11110000 | hi << 1
        w = synth.i2c([[(first >> 1, False, [lo, 0x11], False),
                        (first >> 1, True, [0x22], True)]], freq=100e3)
        res = self.decode(self.capture(w, 10e6))
        segs = res["transactions"][0]["segments"]
        self.assertEqual(segs[0]["address"], 0x25A)
        self.assertEqual(segs[0]["data"], [0x11])
        self.assertEqual((segs[1]["address"], segs[1]["read"], segs[1]["data"]),
                         (0x25A, True, [0x22]))


class UartTest(CaptureTest):
    def decode(self, cap, ch="0", **kw):
        return decode.decode_uart_line(cap, cap.channel(ch), **kw)

    def data(self, res):
        return [bytes(m["bytes"]) for m in res["messages"]]

    def test_auto_baud_115200(self):
        msgs = [b"Hello, world!\r\n", b"\x00\xff\x55\xaa"]
        w = synth.uart(msgs, baud=115200)
        res = self.decode(self.capture(w, 10e6))
        self.assertEqual(res["baud"], 115200)
        self.assertRate(res["measured_baud"], 115200, 0.01)
        self.assertEqual(self.data(res), msgs)
        self.assertFalse(any("framing_error" in f for f in res["frames"]))

    def test_auto_baud_common_rates(self):
        for baud, rate in ((9600, 1e6), (57600, 1e6), (460800, 10e6),
                           (921600, 10e6), (1e6, 25e6), (4e6, 50e6)):
            with self.subTest(baud=baud):
                w = synth.uart([b"The quick brown fox 0123456789"], baud=baud)
                res = self.decode(self.capture(w, rate, tail=0))
                self.assertEqual(res["baud"], baud)
                self.assertEqual(self.data(res), [b"The quick brown fox 0123456789"])

    def test_short_burst_without_single_bit_pulse(self):
        # '0' is 0x30: its shortest pulses are two bits long
        w = synth.uart([b"0"], baud=115200)
        res = self.decode(self.capture(w, 10e6))
        self.assertEqual(res["baud"], 115200)
        self.assertEqual(self.data(res), [b"0"])
        self.assertTrue(res["warnings"])

    def test_non_standard_baud_is_measured(self):
        w = synth.uart([b"odd rate"], baud=83333)
        res = self.decode(self.capture(w, 10e6))
        self.assertRate(res["baud"], 83333, 0.01)
        self.assertEqual(self.data(res), [b"odd rate"])

    def test_given_baud_parity_two_stop_bits_csv(self):
        w = synth.uart([b"\x01\x02\x03\xf0"], baud=9600, parity="even", stop=2,
                       bad_parity={2})
        res = self.decode(self.capture(w, 1e6, "csv"), baud=9600, parity="even", stop=2)
        self.assertEqual(self.data(res), [b"\x01\x02\x03\xf0"])
        self.assertEqual([bool(f.get("parity_error")) for f in res["frames"]],
                         [False, False, True, False])

    def test_odd_parity_seven_bits(self):
        w = synth.uart([b"ABC"], baud=19200, bits=7, parity="odd")
        res = self.decode(self.capture(w, 1e6), bits=7, parity="odd")
        self.assertEqual(res["baud"], 19200)
        self.assertEqual(self.data(res), [b"ABC"])
        self.assertFalse(any(f.get("parity_error") for f in res["frames"]))

    def test_wrong_baud_gives_framing_errors(self):
        w = synth.uart([b"\x00\x00\x00"], baud=115200)
        res = self.decode(self.capture(w, 10e6), baud=230400)
        self.assertTrue(any(f.get("framing_error") for f in res["frames"]))

    def test_inverted_line(self):
        w = synth.uart([b"inv"], baud=38400, invert=True)
        res = self.decode(self.capture(w, 2e6), invert=True)
        self.assertEqual(self.data(res), [b"inv"])

    def test_idle_line(self):
        w = synth.Wave({0: 1})
        w.wait(1e-3)
        res = self.decode(self.capture(w, 1e6))
        self.assertIsNone(res["baud"])
        self.assertEqual(res["frames"], [])


class CliTest(CaptureTest):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            decode.main(argv)
        return out.getvalue(), err.getvalue()

    def test_examples_decode(self):
        with contextlib.redirect_stdout(io.StringIO()):
            synth.examples(self.tmp.name)
        for name, args in synth.EXAMPLES.items():
            proto, *rest = args.split()
            with self.subTest(name=name):
                out, err = self.run_cli([proto, os.path.join(self.tmp.name, name)] + rest)
                self.assertEqual(err, "")
                self.assertIn({"spi": "SCK: 1 MHz", "i2c": "SCL: 99.99 kHz",
                               "uart": "115200 baud"}[proto], out)

    def test_uart_two_lines_json(self):
        w = synth.uart([b"ping\n"], baud=115200, ch=0)
        w.t = 0
        w = synth.uart([b"pong\n"], baud=115200, ch=1, wave=w, lead_bits=100)
        path = os.path.join(self.tmp.name, "u.vcd")
        synth.write(path, w.sample(10e6, 50e-6), 10e6)
        out, _ = self.run_cli(["uart", path, "--rx", "0", "--tx", "ch1", "--json"])
        res = json.loads(out)
        texts = [bytes(line["messages"][0]["bytes"]) for line in res["lines"]]
        self.assertEqual(texts, [b"ping\n", b"pong\n"])

    def test_spi_text_output(self):
        w = synth.spi([[0xDE, 0xAD]], [[0xBE, 0xEF]], freq=1e6)
        path = os.path.join(self.tmp.name, "s.csv")
        synth.write(path, w.sample(10e6, 10e-6), 10e6)
        out, _ = self.run_cli(["spi", path, "--sck", "0", "--mosi", "1",
                               "--miso", "2", "--cs", "3", "--frames"])
        self.assertIn("MOSI DE AD", out)
        self.assertIn("MISO BE EF", out)


if __name__ == "__main__":
    unittest.main()
