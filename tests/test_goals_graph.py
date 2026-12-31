"""Layout of the “Graph” view of the goals tab: layers, order inside a layer, coordinates, title wrapping.

The functions live in page.html between the `// <dag-layout>` and `// </dag-layout>` markers and use no DOM; each test
runs that block under node with one expression and compares the JSON result with values worked out by hand.
Edges are {child, parent}: the parent is the wider goal and is drawn above.
"""
import itertools
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sessionbrowser", "page.html")
NODE = shutil.which("node")
SIZE = {"w": 180, "h": 60, "gx": 24, "gy": 40, "pad": 10}


def block():
    with open(PAGE, encoding="utf-8") as f:
        text = f.read()
    start, end = text.index("// <dag-layout>"), text.index("// </dag-layout>")
    return text[start:end]


def E(*pairs):
    """E("b<a", ...): b is a child of a."""
    return [{"child": c, "parent": p} for c, p in (s.split("<") for s in pairs)]


CHAIN = (["a", "b", "c"], E("b<a", "c<b"))
DIAMOND = (["top", "b", "c", "leaf"], E("b<top", "c<top", "leaf<b", "leaf<c"))
LONG = (["a", "b", "c"], E("b<a", "c<b", "c<a"))
TWO_ROOTS = (["r1", "r2", "x", "y"], E("x<r1", "y<r2"))
SIDES = (["income", "career", "wapp", "search", "pet", "fork"],
         E("career<income", "wapp<career", "search<wapp", "pet<career", "fork<pet"))


@unittest.skipUnless(NODE, "node is not installed")
class DagLayoutTest(unittest.TestCase):
    def js(self, expr):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.js")
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(block() + f"\nprocess.stdout.write(JSON.stringify({expr}));\n")
            out = subprocess.run([NODE, path], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr.decode("utf-8", "replace")[-600:])
        return json.loads(out.stdout.decode("utf-8"))

    def layers(self, ids, edges):
        got = self.js(f"dagLayers({json.dumps(ids)}, {json.dumps(edges)})")
        return {i: k for k, layer in enumerate(got) for i in layer}

    def layout(self, ids, edges, names=None):
        return self.js(f"dagLayout({json.dumps(ids)}, {json.dumps(edges)}, "
                       f"Object.assign({json.dumps(SIZE)}, {{names: {json.dumps(names or {})}}}))")

    # ------------------------------------------------------------ layers

    def test_layers(self):
        self.assertEqual(self.layers(*CHAIN), {"a": 0, "b": 1, "c": 2})
        self.assertEqual(self.layers(*DIAMOND), {"top": 0, "b": 1, "c": 1, "leaf": 2})  # the leaf is drawn once
        self.assertEqual(self.layers(*LONG), {"a": 0, "b": 1, "c": 2})  # the longest path, not the short edge
        self.assertEqual(self.layers(*TWO_ROOTS), {"r1": 0, "r2": 0, "x": 1, "y": 1})
        self.assertEqual(self.layers(*SIDES),
                         {"income": 0, "career": 1, "wapp": 2, "pet": 2, "search": 3, "fork": 3})

    def test_hidden_node_drops_its_edges_and_its_only_child_becomes_a_root(self):
        ids, edges = DIAMOND[0] + ["x"], DIAMOND[1] + E("x<b")
        shown = [i for i in ids if i != "b"]
        self.assertEqual(self.layers(shown, edges), {"top": 0, "c": 1, "leaf": 2, "x": 0})
        lay = self.layout(shown, edges)
        self.assertEqual(sorted(lay["nodes"]), sorted(shown))
        self.assertEqual(sorted((e["child"], e["parent"]) for e in lay["edges"]),
                         [("c", "top"), ("leaf", "c")])

    # ------------------------------------------------------------ order

    def order(self, layers, edges, names):
        return self.js(f"dagOrder({json.dumps(layers)}, {json.dumps(edges)}, {json.dumps(names)})")

    def crossings(self, order, edges):
        return self.js(f"dagCrossings({json.dumps(order)}, {json.dumps(edges)})")

    def test_barycentre_removes_crossings(self):
        # by title the second and third rows would be X Y and P Q: both cross; under their parents they do not
        edges = E("x<b", "y<a", "p<y", "q<x")
        names = {"a": "A", "b": "B", "x": "X", "y": "Y", "p": "P", "q": "Q"}
        by_title = [["a", "b"], ["x", "y"], ["p", "q"]]
        self.assertEqual(self.crossings(by_title, edges), 2)
        got = self.order(by_title, edges, names)
        self.assertEqual(got, [["a", "b"], ["y", "x"], ["p", "q"]])
        self.assertEqual(self.crossings(got, edges), 0)

    def test_upward_sweep_reorders_the_roots(self):
        # x hangs under A and C, y under B: no order of the lower row alone helps, the roots must become A C B
        edges = E("x<a", "x<c", "y<b")
        names = {"a": "A", "b": "B", "c": "C", "x": "X", "y": "Y"}
        self.assertEqual(self.crossings([["a", "b", "c"], ["x", "y"]], edges), 1)
        got = self.order([["a", "b", "c"], ["x", "y"]], edges, names)
        self.assertEqual(got, [["a", "c", "b"], ["x", "y"]])
        self.assertEqual(self.crossings(got, edges), 0)

    def test_order_starts_from_titles_not_ids(self):
        names = {"a1": "Beta", "b1": "Alpha"}
        self.assertEqual(self.order([["a1", "b1"]], [], names), [["b1", "a1"]])
        self.assertEqual(self.order([["b1", "a1"]], [], {"a1": "Same", "b1": "Same"}), [["a1", "b1"]])  # then by id

    def test_ids_named_like_object_members(self):
        """A node id is the transliterated title: «Constructor» is `constructor`, which `in {}` finds on every object."""
        ids, edges = ["constructor", "kid", "x"], E("kid<constructor")
        self.assertEqual(self.layers(ids, edges), {"constructor": 0, "x": 0, "kid": 1})
        lay = self.check_geometry(ids, edges)
        self.assertEqual(sorted(lay["nodes"]), sorted(ids))

    def test_same_input_in_another_order_gives_the_same_layout(self):
        ids = ["top", "b", "c", "leaf", "r2", "z", "w"]
        edges = DIAMOND[1] + E("z<r2", "z<c", "w<b", "w<r2")
        names = {i: i.upper() for i in ids}
        first = self.layout(ids, edges, names)
        for k, perm in enumerate(itertools.islice(itertools.permutations(range(len(ids))), 0, 5000, 997)):
            again = self.layout([ids[i] for i in perm], edges[::-1] if k % 2 else edges, names)
            self.assertEqual(again["nodes"], first["nodes"])
            self.assertEqual(sorted(json.dumps(e, sort_keys=True) for e in again["edges"]),
                             sorted(json.dumps(e, sort_keys=True) for e in first["edges"]))

    # ------------------------------------------------------------ geometry

    def check_geometry(self, ids, edges):
        lay = self.layout(ids, edges)
        w, h = SIZE["w"], SIZE["h"]
        boxes = lay["nodes"]
        for a, b in itertools.combinations(ids, 2):
            A, B = boxes[a], boxes[b]
            apart = A["x"] + w <= B["x"] or B["x"] + w <= A["x"] or A["y"] + h <= B["y"] or B["y"] + h <= A["y"]
            self.assertTrue(apart, f"{a} and {b} overlap: {A} {B}")
        for e in edges:
            self.assertGreaterEqual(boxes[e["child"]]["y"], boxes[e["parent"]]["y"] + h, e)
        for n in boxes.values():
            self.assertTrue(0 <= n["x"] and n["x"] + w <= lay["width"] and 0 <= n["y"] and n["y"] + h <= lay["height"], n)
        for e in lay["edges"]:
            nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", e["d"])]
            self.assertTrue(nums and all(0 <= x <= lay["width"] for x in nums[0::2]), e)
            self.assertTrue(all(0 <= y <= lay["height"] for y in nums[1::2]), e)
            self.assertTrue(0 <= e["lx"] <= lay["width"] and 0 <= e["ly"] <= lay["height"], e)
        return lay

    def test_geometry(self):
        for ids, edges in (CHAIN, DIAMOND, LONG, TWO_ROOTS, SIDES):
            self.check_geometry(ids, edges)
        wide = (["r"] + [f"k{i}" for i in range(6)] + ["m"], E(*[f"k{i}<r" for i in range(6)], "m<k0", "m<k5"))
        lay = self.check_geometry(*wide)
        self.assertGreaterEqual(lay["width"], 6 * SIZE["w"] + 5 * SIZE["gx"])

    def test_long_edge_bends_around_the_box_it_passes(self):
        # a -> b -> c and a -> c: straight down, a -> c would run under b's box and hide (and hide its weight)
        lay = self.check_geometry(*LONG)
        b = lay["nodes"]["b"]
        e = next(e for e in lay["edges"] if (e["child"], e["parent"]) == ("c", "a"))
        nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", e["d"])]
        beside = [(x, y) for x, y in zip(nums[0::2], nums[1::2]) if b["y"] <= y <= b["y"] + SIZE["h"]]
        self.assertTrue(beside, e["d"])  # the edge has points on b's layer
        for x, y in beside:
            self.assertTrue(x < b["x"] or x > b["x"] + SIZE["w"], (x, y, b))
        self.assertFalse(b["x"] <= e["lx"] <= b["x"] + SIZE["w"] and b["y"] <= e["ly"] <= b["y"] + SIZE["h"], e)

    def test_children_sit_under_their_parents(self):
        n = self.layout(*DIAMOND)["nodes"]
        mid = (n["b"]["x"] + n["c"]["x"]) / 2
        self.assertEqual((n["top"]["x"], n["leaf"]["x"]), (mid, mid))
        n = self.layout(*CHAIN)["nodes"]
        self.assertEqual({v["x"] for v in n.values()}, {SIZE["pad"]})
        n = self.layout(["r1", "r2", "x"], E("x<r1"))["nodes"]  # an only child under the left root, not midway
        self.assertEqual(n["x"]["x"], n["r1"]["x"])
        self.assertLess(n["r1"]["x"], n["r2"]["x"])

    # ------------------------------------------------------------ titles

    def test_wrap_cuts_by_characters_with_an_ellipsis(self):
        wrap = lambda t, per, n: self.js(f"dagWrap({json.dumps(t)}, {per}, {n})")
        self.assertEqual(wrap("Income", 14, 2), ["Income"])
        self.assertEqual(wrap("Shipments online-orders for showroom", 14, 2), ["Shipments", "online-orders…"])
        self.assertEqual(wrap("Shipments online-orders", 14, 2), ["Shipments", "online-orders"])
        self.assertEqual(wrap("Supercalifragilistics", 10, 2), ["Supercalif", "ragilisti…"])


if __name__ == "__main__":
    unittest.main()
