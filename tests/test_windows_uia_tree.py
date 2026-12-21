"""The in-process UIA reader must prune offscreen branches and deep trees."""

from freefall.act import windows_uia


class FakeElement:
    def __init__(self, name, *, offscreen=False, children=()):
        self.name = name
        self.CachedIsOffscreen = offscreen
        self.children = list(children)


class FakeWalker:
    def __init__(self, children):
        self.children = children

    def GetFirstChildElementBuildCache(self, parent, cache):
        items = self.children.get(parent, ())
        return items[0] if items else None

    def GetNextSiblingElementBuildCache(self, sibling, cache):
        for items in self.children.values():
            for i, item in enumerate(items[:-1]):
                if item is sibling:
                    return items[i + 1]
        return None


class FakeUIA:
    def __init__(self, children):
        self.ControlViewWalker = FakeWalker(children)


def _names(elements):
    return [e.name for e in elements]


def test_tree_walk_prunes_offscreen_subtrees_and_depth():
    root = FakeElement("root")
    deep = FakeElement("deep")
    a1 = FakeElement("a1", children=[deep])
    a = FakeElement("a", children=[a1])
    hidden_child = FakeElement("hidden_child")
    hidden = FakeElement("hidden", offscreen=True, children=[hidden_child])
    b = FakeElement("b")
    uia = FakeUIA({root: [a, hidden, b], a: [a1], a1: [deep]})

    walked = list(windows_uia._descendants_cached(root, uia, object(), max_depth=2))
    assert _names(walked) == ["a", "b", "a1"]
    assert "deep" not in _names(walked)
    assert "hidden_child" not in _names(walked)


def test_tree_walk_honors_node_budget():
    root = FakeElement("root")
    children = [FakeElement(f"child{i}") for i in range(10)]
    uia = FakeUIA({root: children})
    walked = list(windows_uia._descendants_cached(root, uia, object(), max_depth=4, max_nodes=3))
    assert _names(walked) == ["child0", "child1", "child2"]
