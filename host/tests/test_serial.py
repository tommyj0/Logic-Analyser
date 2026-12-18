"""Checks la.py's serial-bridge command words against rtl/headers/sump.vh."""

import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import la  # noqa: E402


def header_defines():
    path = os.path.join(HERE, "..", "..", "rtl", "headers", "sump.vh")
    with open(path) as f:
        text = f.read()
    defs = {}
    for name, val in re.findall(r"`define[ \t]+(\w+)[ \t]+(\S+)", text):
        defs[name] = int(val[3:], 16) if val.startswith("8'h") else int(val)
    return defs


class SerialCfgTest(unittest.TestCase):
    def setUp(self):
        self.d = header_defines()

    def field(self, word, lsb, width):
        return (word >> lsb) & ((1 << width) - 1)

    def test_opcodes_match_rtl(self):
        self.assertEqual(la.SERIAL_CFG, self.d["SUMP_SERIAL_CFG"])
        self.assertEqual(la.SERIAL_ENTER, self.d["SUMP_SERIAL_ENTER"])

    def test_fields(self):
        w = la.serial_cfg_word(9600, "jxadc", tx=7, rx=10, parity="O", stopbits=2)
        d = self.d
        self.assertEqual(self.field(w, d["SER_CPB_LSB"], 20), 10417)
        self.assertEqual(self.field(w, d["SER_HDR_LSB"], 2), 3)
        self.assertEqual(self.field(w, d["SER_TX_LSB"], 3), 4)
        self.assertEqual(self.field(w, d["SER_RX_LSB"], 3), 7)
        self.assertEqual(self.field(w, d["SER_PAR_LSB"], 2), 2)
        self.assertEqual(self.field(w, d["SER_STOP2"], 1), 1)
        self.assertEqual(self.field(w, d["SER_ENABLE"], 1), 1)

    def test_defaults_and_detach(self):
        w = la.serial_cfg_word(115200)
        self.assertEqual(self.field(w, 0, 20), 868)
        self.assertEqual(self.field(w, self.d["SER_HDR_LSB"], 2), 2)      # JC
        self.assertEqual(self.field(w, self.d["SER_TX_LSB"], 3), 1)       # pin 2
        self.assertEqual(self.field(w, self.d["SER_RX_LSB"], 3), 2)       # pin 3
        self.assertEqual(la.serial_cfg_word(115200, enable=False) >> 31, 0)

    def test_rejects_bad_settings(self):
        for kwargs in ({"tx": 5}, {"rx": 11}, {"header": "jd"}, {"parity": "M"},
                       {"stopbits": 3}):
            with self.assertRaises(ValueError):
                la.serial_cfg_word(115200, **kwargs)
        with self.assertRaises(ValueError):
            la.serial_cfg_word(50_000_000)       # fewer than 8 clocks per bit
        with self.assertRaises(ValueError):
            la.serial_cfg_word(50)               # divisor needs more than 20 bits



class AutoBaudTest(unittest.TestCase):
    def test_opcodes_match_rtl(self):
        d = header_defines()
        self.assertEqual(la.BAUD_MEASURE, d["SUMP_BAUD_MEASURE"])
        self.assertEqual(la.BAUD_READ, d["SUMP_BAUD_READ"])

    def test_snap(self):
        self.assertEqual(la.snap_baud(la.CLK_HZ / 868), 115200)
        self.assertEqual(la.snap_baud(la.CLK_HZ / 10417), 9600)
        self.assertEqual(la.snap_baud(9400), 9600)          # 2% slow target
        self.assertEqual(la.snap_baud(100_000), 100_000)    # not a standard rate


if __name__ == "__main__":
    unittest.main()
