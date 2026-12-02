"""Interactive original-image evidence viewer with independent candidate layers."""
from __future__ import annotations

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QBrush, QColor, QPainterPath, QPainterPathStroker, QPen, QPolygonF
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QLabel, QPushButton, QSlider,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from map_validator.individual_evidence import build_overlay_candidates


class EvidenceLayers(QWidget):
    """A tree controls scene items without changing the source pixmap or analysis."""

    def __init__(self, viewer, analysis: dict, parent=None):
        super().__init__(parent)
        self.viewer = viewer
        self.scene = viewer.scene()
        self.layers = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 0, 0, 0)
        layout.addWidget(QLabel("후보 표시 · 체크한 항목만 표시"))
        actions = QHBoxLayout()
        select = QPushButton("전체 선택")
        clear = QPushButton("전체 해제")
        solo = QPushButton("단독 보기")
        for button in (select, clear, solo):
            actions.addWidget(button)
        layout.addLayout(actions)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        layout.addWidget(self.tree, 1)
        self.labels = QCheckBox("후보 라벨 표시")
        self.labels.setChecked(True)
        layout.addWidget(self.labels)
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setRange(10, 100)
        self.opacity.setValue(100)
        self.opacity_label = QLabel("오버레이 투명도: 100% (불투명)")
        layout.addWidget(self.opacity_label)
        layout.addWidget(self.opacity)

        candidates = analysis.get("overlay_candidates")
        if not isinstance(candidates, list) or "routes" in analysis:
            candidates = build_overlay_candidates(analysis)
        categories = {}
        subgroups = {}
        for candidate in candidates:
            category = candidate["category"]
            if category not in categories:
                root = QTreeWidgetItem(self.tree, [category])
                root.setFlags(root.flags() | Qt.ItemFlag.ItemIsUserCheckable |
                              Qt.ItemFlag.ItemIsAutoTristate)
                root.setCheckState(0, Qt.CheckState.Unchecked)
                categories[category] = root
            root = categories[category]
            parent_label = candidate.get("parent_label")
            if parent_label:
                key = (category, parent_label)
                if key not in subgroups:
                    parent_item = QTreeWidgetItem(root, [parent_label])
                    parent_item.setFlags(parent_item.flags() | Qt.ItemFlag.ItemIsUserCheckable |
                                         Qt.ItemFlag.ItemIsAutoTristate)
                    parent_item.setCheckState(0, Qt.CheckState.Unchecked)
                    subgroups[key] = parent_item
                root = subgroups[key]
            item = QTreeWidgetItem(root, [candidate["label"]])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked)
            if candidate.get("type") != "route":
                item.setForeground(0, QBrush(QColor(candidate["color"])))
            metadata = candidate.get("metadata", {})
            details = []
            for key, title in (("length_px", "길이(px)"), ("angle_deg", "기울기(°)"),
                               ("member_ids", "병합 전 후보"), ("confidence", "신뢰도"),
                               ("approach_id", "진입"), ("intersection_ids", "교차로"),
                               ("exit_ids", "진출"), ("status", "상태"),
                               ("reason", "사유"), ("review_flags", "검수 필요")):
                if metadata.get(key) is not None:
                    details.append(f"{title}: {metadata[key]}")
            if details:
                item.setToolTip(0, "\n".join(details))
            geometry, label = self._create_graphics(candidate)
            self.layers.append((item, geometry, label))
        for (_, name), root in subgroups.items():
            root.setText(0, f"{name} ({root.childCount()})")
            root.setExpanded(True)
        for category, root in categories.items():
            count = (sum(root.child(i).childCount() for i in range(root.childCount()))
                     if category in ("경로선","미완성 경로") else root.childCount())
            root.setText(0, f"{category} ({count})")
            root.setExpanded(category != "미완성 경로" and not category.startswith("원시 선분") and root.childCount() <= 12)
        if not candidates:
            layout.addWidget(QLabel("표시할 후보 데이터가 없습니다."))
        self.tree.itemChanged.connect(lambda *_: self._refresh())
        self.labels.toggled.connect(self._refresh)
        self.opacity.valueChanged.connect(self._refresh)
        select.clicked.connect(lambda: self._set_all(True))
        clear.clicked.connect(lambda: self._set_all(False))
        solo.clicked.connect(self._solo)
        self._refresh()

    def _create_graphics(self, candidate):
        color = QColor(candidate["color"])
        pen = QPen(color)
        pen.setWidthF(1.2 if candidate.get("debug") else 2.0)
        children = []
        anchor = candidate.get("point")
        route_parts = candidate.get("route_parts")
        if route_parts is not None:
            color = QColor("#ffd700")
            pen.setColor(color)
            # Combine consecutive centreline pieces of the same width/type
            # so internal graph vertices do not create artificial end caps.
            merged = []
            for part in route_parts:
                if (merged and part["points"] and merged[-1]["points"]
                        and part.get("kind") == merged[-1].get("kind")
                        and part.get("candidate_id") == merged[-1].get("candidate_id")
                        and merged[-1]["points"][-1] == part["points"][0]):
                    merged[-1]["points"].extend(part["points"][1:])
                else:
                    merged.append({**part,"points":list(part["points"])})
            route_parts = merged
        path_specs = (route_parts if route_parts is not None else
                      [{"points": path} for path in candidate.get("paths", [])])
        for spec in path_specs:
            path = spec["points"]
            if len(path) < 2:
                continue
            points = [QPointF(float(x), float(y)) for x, y in path]
            shape = QPainterPath(points[0])
            for point in points[1:]:
                shape.lineTo(point)
            path_pen = QPen(pen)
            if route_parts is not None:
                path_pen.setColor(QColor("#ffd700"))
                path_pen.setWidthF(1.8)
                if spec.get("kind") == "inferred_gap":
                    path_pen.setStyle(Qt.PenStyle.DashLine)
                # Only the outline is painted. The original RGB route remains visible.
                stroker = QPainterPathStroker()
                stroker.setWidth(max(3.0,float(spec.get("width_px") or 8.0)+2.0))
                stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                stroker.setCapStyle(Qt.PenCapStyle.FlatCap)
                shape = stroker.createStroke(shape)
            children.append(self.scene.addPath(shape, path_pen))
            if anchor is None:
                anchor = path[0]
        for polygon in candidate.get("polygons", []):
            if not polygon:
                continue
            points = [QPointF(float(x), float(y)) for x, y in polygon]
            if len(points) >= 3:
                children.append(self.scene.addPolygon(QPolygonF(points), pen))
            elif len(points) == 2:
                children.append(self.scene.addLine(
                    points[0].x(), points[0].y(), points[1].x(), points[1].y(), pen))
            else:
                children.append(self.scene.addEllipse(
                    points[0].x() - 2, points[0].y() - 2, 4, 4, pen, QBrush(color)))
            if anchor is None:
                anchor = polygon[0]
        point = candidate.get("point")
        if point is not None and candidate.get("type") != "roi":
            x, y = map(float, point)
            radius = 6 if candidate.get("type") == "point" else 3
            children.append(self.scene.addEllipse(
                x - radius, y - radius, radius * 2, radius * 2, pen))
        geometry = self.scene.createItemGroup(children)
        geometry.setZValue(15 if route_parts is not None else 10)
        label = self.scene.addSimpleText(candidate["label"])
        label.setBrush(QBrush(color))
        font = label.font()
        font.setPixelSize(14)
        font.setBold(True)
        label.setFont(font)
        label.setPen(QPen(QColor("#151515"), 0.7))
        label.setZValue(20)
        x, y = map(float, anchor or (0, 0))
        bounds = self.scene.sceneRect()
        size = label.boundingRect()
        label.setPos(max(0, min(x + 7, bounds.width() - size.width())),
                     max(0, min(y - size.height() - 4, bounds.height() - size.height())))
        geometry.hide()
        label.hide()
        return geometry, label

    def _set_all(self, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.tree.blockSignals(True)
        try:
            for i in range(self.tree.topLevelItemCount()):
                self.tree.topLevelItem(i).setCheckState(0, state)
        finally:
            self.tree.blockSignals(False)
        self._refresh()

    def _solo(self):
        selected = self.tree.currentItem()
        if selected is None:
            return
        self.tree.blockSignals(True)
        try:
            for i in range(self.tree.topLevelItemCount()):
                self.tree.topLevelItem(i).setCheckState(0, Qt.CheckState.Unchecked)
            selected.setCheckState(0, Qt.CheckState.Checked)
        finally:
            self.tree.blockSignals(False)
        self._refresh()

    def _refresh(self, *_):
        opacity = self.opacity.value() / 100.0
        self.opacity_label.setText(f"오버레이 표시 강도: {self.opacity.value()}%")
        for item, geometry, label in self.layers:
            visible = item.checkState(0) == Qt.CheckState.Checked
            geometry.setVisible(visible)
            geometry.setOpacity(opacity)
            label.setVisible(visible and self.labels.isChecked())
            label.setOpacity(opacity)
