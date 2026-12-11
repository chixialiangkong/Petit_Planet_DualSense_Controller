"""Recognize menu layouts from a normalized RGB image."""
from __future__ import annotations

from functools import lru_cache
from statistics import median

from .menu_selection import MenuLayout, Point

SAMPLE_WIDTH = 550


def _segments(mask):
    start = None
    for i, item in enumerate(mask):
        if item and start is None:
            start = i
        elif not item and start is not None:
            yield start, i
            start = None
    if start is not None:
        yield start, i + 1


def _dialog_layout(image) -> MenuLayout | None:
    w, h = image.size
    pixels = image.load()

    def paper(pixel):
        r, g, b = pixel
        return r >= 222 and g >= 220 and 183 <= b <= 224 and 12 <= r - b <= 36

    # Verify the dialogue bubble independently of the dark choice backgrounds.
    bubble_samples = [
        paper(pixels[int(w*x), int(h*y)])
        for x in (.32, .43, .54, .65, .70)
        for y in (.81, .89, .93)
    ]
    if sum(bubble_samples) < 10:
        return None

    centers = _choice_centers(image, (.60, .29, .89, .73))
    if 2 <= len(centers) <= 5:
        if all(abs(x-centers[0][0]) < w*.085 for x, _ in centers):
            return MenuLayout("dialog", tuple((p,) for p in centers))
    if not centers:
        marker = _continue_marker(image)
        if marker is not None:
            return MenuLayout("dialog_continue", ((marker,),))
    return MenuLayout("dialog", ())


def _continue_marker(image) -> Point | None:
    """Find the small yellow continue indicator below the dialogue text."""
    w, h = image.size
    pixels = image.load()
    points = []
    for y in range(round(h*.958), round(h*.992)):
        for x in range(round(w*.485), round(w*.515)):
            r, g, b = pixels[x, y]
            if r >= 205 and g >= 165 and g-b >= 45 and 8 <= r-g <= 44:
                points.append((x, y))
    if len(points) < 10:
        return None
    xs, ys = zip(*points)
    if not 3 <= max(xs)-min(xs) <= 10 or not 2 <= max(ys)-min(ys) <= 8:
        return None
    return round(median(xs)), round(median(ys))


def _choice_centers(image, region: tuple[float, float, float, float]) -> list[Point]:
    w, h = image.size
    pixels = image.load()

    def choice(pixel):
        r, g, b = pixel
        return 30 <= r <= 95 and 2 <= r - g <= 17 and 1 <= g - b <= 15

    def lettering(pixel):
        r, g, b = pixel
        return r >= 150 and g >= 140 and b >= 110 and -5 <= r-g <= 32 and g-b >= 0

    left, top, right, bottom = region
    x0, y0, x1, y1 = int(w*left), int(h*top), int(w*right), int(h*bottom)
    spans = []
    for y in range(y0, y1):
        groups = []
        for start, end in _segments(choice(pixels[x, y]) for x in range(x0, x1)):
            if end-start < 3:
                continue
            if groups and start-groups[-1][1] <= w*.095:
                left, _, count = groups[-1]
                groups[-1] = (left, end, count+end-start)
            else:
                groups.append((start, end, end-start))
        candidates = [
            (left, right, count) for left, right, count in groups
            if w*.078 <= right-left <= w*.24 and count >= (right-left)*.28
        ]
        l, r, _ = max(candidates, key=lambda area: area[2], default=(0, 0, 0))
        spans.append((l+x0, r+x0))
    centers = []
    bands: list[tuple[int, int]] = []
    for a, b in _segments(r > l for l, r in spans):
        if bands and a-bands[-1][1] <= max(1, round(h*.005)):
            bands[-1] = (bands[-1][0], b)
        else:
            bands.append((a, b))
    for a, b in bands:
        if not h*.026 <= b-a <= h*.075:
            continue
        lefts, rights = zip(*((l, r) for l, r in spans[a:b] if r > l))
        l, r = int(median(lefts)), int(median(rights))
        # Choices have pale lettering inside a dark capsule.
        if sum(lettering(pixels[x, y]) for x in range(l, r)
               for y in range(a+y0, b+y0)) < w*.026:
            continue
        centers.append(((l+r)//2, (a+b)//2+y0))
    return centers


def detect_layout(image) -> MenuLayout | None:
    if image.width != SAMPLE_WIDTH or not 190 <= image.height <= 440:
        return None
    return _bag_layout(image) or _dialog_layout(image)


def _bag_cream(pixel):
    r, g, b = pixel
    return 205 <= r <= 250 and 0 <= r-g <= 16 and 12 <= r-b <= 40


def _bag_cell_scorer(image):
    px = image.load()
    radius = max(4, round(image.height*.034))
    directions = ((1, 0), (0, 1), (-1, 0), (0, -1),
                  (.707, .707), (-.707, .707), (-.707, -.707), (.707, -.707))
    offsets = [
        (round(dx*(radius+3)), round(dy*(radius+3)),
         tuple((round(dx*d), round(dy*d)) for d in range(radius-2, radius+2)))
        for dx, dy in directions
    ]

    @lru_cache(maxsize=None)
    def cell_score(x, y):
        score = 0
        for outer_x, outer_y, inner in offsets:
            a = px[x+outer_x, y+outer_y]
            if not _bag_cream(a):
                continue
            for dx, dy in inner:
                b = px[x+dx, y+dy]
                if max(abs(v-u) for v, u in zip(a, b)) >= 5:
                    score += 1
                    break
        return score

    return cell_score


def detect_bag_scroll_edge(image, reference: MenuLayout, direction: int) -> tuple[Point, ...]:
    """Track one edge of the known grid, independently of full menu detection."""
    rows = reference.grid_rows if reference.kind == "bag_item" else reference.rows
    if len(rows) < 3 or any(len(row) != 4 for row in rows):
        return ()
    edge, inner = (rows[-1], rows[-2]) if direction > 0 else (rows[0], rows[1])
    edge_y = edge[0][1]
    pitch = abs(edge_y - inner[0][1])
    if not image.height*.065 <= pitch <= image.height*.12:
        return ()
    score_cell = _bag_cell_scorer(image)

    def row_at(y, row):
        return [max((score_cell(x+dx, y), -abs(dx), x+dx) for dx in (-3, -1, 0, 1, 3))
                for x, _ in row]

    minimum_y, maximum_y = round(image.height*.09), round(image.height*.88)
    candidates = []
    for y in range(max(minimum_y, edge_y-pitch+4), min(maximum_y, edge_y+pitch-4)+1, 2):
        if (y-edge_y)*direction < -4:
            continue
        adjacent_y = y-direction*pitch
        if not minimum_y <= adjacent_y <= maximum_y:
            continue
        cells = row_at(y, edge)
        neighbors = row_at(adjacent_y, inner)
        if min(score for score, _, _ in cells + neighbors) >= 5:
            strength = sum(score for score, _, _ in cells + neighbors)
            candidates.append((strength, -abs(y-edge_y), tuple((x, y) for _, _, x in cells)))
    return max(candidates, default=(0, 0, ()))[2]


def _bag_layout(image) -> MenuLayout | None:
    w, h = image.size
    px = image.load()

    # The bag has a cream panel at the right and a darker currency pill
    # in its header. The panel alone also occurs in other game menus.
    panel = [(int(w*x), int(h*y)) for x in (.93, .98) for y in (.15, .31, .49, .68, .84)]
    pill = [px[int(w*x), int(h*.036)] for x in (.865, .88, .895, .907)]
    if sum(_bag_cream(px[x, y]) for x, y in panel) < 8 or sum(max(p) < 115 for p in pill) < 3:
        return None
    detail_rows = None
    detail_samples = [px[int(w*x), int(h*y)] for x in (.48, .54, .59, .64) for y in (.40, .49, .57)]
    if sum(_bag_cream(pixel) for pixel in detail_samples) >= 10:
        detail_rows = ()
        centers = _choice_centers(image, (.45, .50, .73, .93))
        if 1 <= len(centers) <= 7 and max(x for x, _ in centers)-min(x for x, _ in centers) < w*.08:
            detail_rows = tuple((point,) for point in centers)

    radius = max(4, round(h*.034))
    cell_score = _bag_cell_scorer(image)

    # The column geometry stays fixed, but scrolling shifts every row by a
    # fraction of the row pitch. Score the visible grid at several phases.
    reach = max(2, round(h*.014))
    margin = radius+3+reach
    categories = _bag_categories(image)

    def bag_layout(rows):
        if detail_rows is not None:
            return MenuLayout("bag_item", detail_rows, categories, rows)
        return MenuLayout("bag", rows, categories)

    best_rows = ()
    best_score = 0
    for offset, pitch_x, first_y, pitch_y in (
        (.428, .086, .128, .085),
        (.477, .0964, .138, .0955),
        (.606, .0889, .111, .0889),
    ):
        cols = [round(w-h*(offset-col*pitch_x)) for col in range(4)]
        if cols[0] <= margin or cols[-1] >= w-margin:
            continue
        @lru_cache(maxsize=None)
        def row_at(y):
            cells = [
                max((cell_score(x+dx, y), -abs(dx), x+dx)
                    for dx in range(-reach, reach+1, 2))
                for x in cols
            ]
            if any(score < 5 for score, _, _ in cells):
                return 0, ()
            return sum(score for score, _, _ in cells), tuple((x, y) for _, _, x in cells)

        min_y, max_y = round(h*.09), round(h*.88)
        for phase in (0, -.25, .25, -.5, -.375, .375, -.125, .125):
            rows = []
            total_score = 0
            row = -1
            while (y := round(h*(first_y+(row+phase)*pitch_y))) <= max_y:
                row += 1
                if y < min_y:
                    continue
                score, _, line = max(
                    (score, -abs(cy-y), cells)
                    for cy in range(max(min_y, y-reach), min(max_y, y+reach)+1, 2)
                    for score, cells in (row_at(cy),)
                )
                if line:
                    rows.append(line)
                    total_score += score
            if (len(rows), total_score) > (len(best_rows), best_score):
                best_rows, best_score = tuple(rows), total_score
            if len(rows) >= 9 and phase == 0:
                return bag_layout(tuple(rows))
        if len(best_rows) >= 8:
            break
    if len(best_rows) >= 3:
        return bag_layout(best_rows)
    if categories or detail_rows is not None:
        return bag_layout(())
    return None


def _bag_categories(image) -> tuple[Point, ...]:
    w, h = image.size
    px = image.load()
    x = round(w-h*.072)
    inner = max(3, round(h*.021))
    outer = round(h*.036)
    if x+outer >= w:
        return ()
    centers = []
    for index in range(6):
        y = round(h*(.318+.073*index))
        distances = [
            sum(abs(a-b) for a, b in zip(px[x+side*inner, y+dy], px[x+side*outer, y+dy]))
            for side in (-1, 1) for dy in (-2, 0, 2)
        ]
        if sum(distance >= 25 for distance in distances) >= 4:
            centers.append((x, y))
    return tuple(centers) if len(centers) == 6 else ()
