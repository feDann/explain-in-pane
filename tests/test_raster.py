"""Check scanline coverage against individual sample points."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "explain-in-pane",
                                "scripts"))
import textkit as tk


class CanvasTests(unittest.TestCase):
    def test_blank_cells_are_independently_mutable_even_after_growth(self):
        cv = tk.Canvas(4, 2)
        cv.at(1, 0)[0] = "A"
        cv.put(2, 1, "B", tk.GREEN)
        before = cv.ansi_rows()
        grid = cv.cells
        self.assertEqual(cv.ansi_rows(), before)
        grid[0][0][0] = "C"
        cv.put(3, 3, "D")
        grid[2][1][0] = "E"
        self.assertEqual(cv.plain(), "CA\n  B\n E\n   D")
        self.assertEqual(grid[1][2][1], tk.GREEN)
        self.assertTrue(all(isinstance(cell, list) for row in grid for cell in row))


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
