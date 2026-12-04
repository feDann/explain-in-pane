"""Check scanline coverage against individual sample points."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "explain-in-pane",
                                "scripts"))
import textkit as tk


class RasterTests(unittest.TestCase):
    def test_coverage_and_compositing(self):
        raster = tk.Raster(0, 0, 7, 3)
        expected = [row.copy() for row in raster.px]
        shapes = [
            [(-2, .125), (6.125, .125), (2, 8)],
            [(7, 0), (0, 5), (0, 0), (7, 5)],
            [(1, 1), (6, 1), (6, 5), (4, 2), (1, 5)],
            [(1, 1), (4, 1), (1, 1)], [],
        ]
        for points in shapes:
            raster.poly(points, tk.BLUE, .6)
            edges = list(zip(points, points[1:] + points[:1]))
            for py, row in enumerate(expected):
                for px, base in enumerate(row):
                    covered = 0
                    for j in range(raster.SS):
                        y = py + (j + .5) / raster.SS
                        for i in range(raster.SS):
                            x = px + (i + .5) / raster.SS
                            crossings = sum((ay > y) != (by > y) and
                                            x < (bx - ax) * (y - ay) / (by - ay) + ax
                                            for (ax, ay), (bx, by) in edges)
                            covered += crossings % 2
                    if covered:
                        row[px] = tk.blend(base or tk.BG, tk.BLUE, .6 * covered / raster.SS**2)
            self.assertEqual(raster.px, expected)
