import unittest

from lightcycles.protocol import LineBuffer, decode, encode


class ProtocolTests(unittest.TestCase):
    def test_roundtrip(self):
        msg = {"t": "tick", "moves": [[1, 2, 3]], "deaths": []}
        self.assertEqual(decode(encode(msg)), msg)

    def test_linebuffer_splits_partial_chunks(self):
        data = encode({"t": "a"}) + encode({"t": "b", "x": 1})
        lb = LineBuffer()
        out = lb.feed(data[:5]) + lb.feed(data[5:12]) + lb.feed(data[12:])
        self.assertEqual(out, [{"t": "a"}, {"t": "b", "x": 1}])

    def test_rejects_non_message(self):
        with self.assertRaises(ValueError):
            decode(b"[1,2]")


if __name__ == "__main__":
    unittest.main()
