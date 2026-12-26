import QtQuick
import QtQuick.Shapes

// Voice EQ: magnitude response of the band chain (RBJ biquads at the SC3's
// 44.1 kHz), log frequency axis 20 Hz - 20 kHz, +-15 dB. Bands come from sc3.dsp.eq:
// the enabled filters of node 0xA2 (kinds as in layouts.EQ_TYPES, view.EQ_KIND).
Item {
    id: eq
    required property Tokens theme
    required property var bands        // [{ kind: "pk" | "ls" | "hs" | "lp" | "hp" | "bp" | "notch", f: Hz, q, g: dB }]
    property int selected: -1          // band being edited: filled handle (index in bands)
    property int selectedSlot: -1      // 1-based slot number highlight when interactive
    property bool editable: false
    property bool eqEnabled: true      // keep bands dimly visible when master EQ is bypassed
    property var spectrum: []          // optional log-spaced RTA bins (0..1) behind the EQ curve
    property real fs: 44100
    property real range: 15
    property string unitHz: "Гц"
    property string unitKhz: "кГц"
    property string unitDb: "дБ"
    property bool useComma: true
    property int hoveredSlot: -1
    property int draggedSlot: -1
    property real activeFreq: 0
    property real activeGain: 0
    property real activeQ: 0.7
    property string activeKind: "pk"
    signal bandSelected(int slotN)
    signal bandEdited(int slotN, real freq, real gain, real q)
    signal bandCommitted(int slotN, real freq, real gain, real q)
    signal bandToggled(int slotN)
    signal slotAdded(real freq, real gain)

    readonly property real padL: 30
    readonly property real padB: 18
    readonly property real plotW: width - padL
    readonly property real plotH: height - padB

    function xOf(f) { return padL + plotW * Math.log(Math.max(20, f) / 20) / Math.log(1000); }
    function yOf(db) { return plotH * (0.5 - db / (2 * range)); }
    function freqOf(x) {
        const frac = Math.max(0, Math.min(1, (x - padL) / Math.max(1, plotW)));
        return Math.round(Math.max(20, Math.min(20000, 20 * Math.pow(1000, frac))));
    }
    function dbOf(y) {
        const db = (0.5 - y / Math.max(1, plotH)) * 2 * range;
        return Math.round(Math.max(-range, Math.min(range, db)) * 10) / 10;
    }
    function isShaped(kind) { return kind === "pk" || kind === "ls" || kind === "hs"; }
    function fmtNum(v, digits) {
        const s = Number(v || 0).toFixed(digits);
        return eq.useComma ? s.replace(".", ",") : s;
    }
    function fmtReadout(f, g, q, kind) {
        const hz = Math.round(Number(f || 0));
        const fTxt = hz >= 1000
            ? eq.fmtNum(hz / 1000, hz % 1000 ? 1 : 0) + " " + eq.unitKhz
            : hz + " " + eq.unitHz;
        const qTxt = "Q " + eq.fmtNum(q, 2);
        if (!eq.isShaped(kind))
            return fTxt + " · " + qTxt;
        const gn = Number(g || 0);
        const sign = gn > 0.05 ? "+" : gn < -0.05 ? "−" : "";
        return fTxt + " · " + sign + eq.fmtNum(Math.abs(gn), 1) + " " + eq.unitDb + " · " + qTxt;
    }

    // |H(e^jw)| in dB of one RBJ cookbook biquad.
    function bandDb(b, f) {
        if (!b || !(b.f > 0) || !(b.q > 0)) return 0;
        const w0 = 2 * Math.PI * b.f / fs;
        const cw = Math.cos(w0), sw = Math.sin(w0);
        const alpha = sw / (2 * b.q);
        const A = Math.pow(10, b.g / 40);
        let b0, b1, b2, a0, a1, a2;
        if (b.kind === "pk") {
            b0 = 1 + alpha * A; b1 = -2 * cw; b2 = 1 - alpha * A;
            a0 = 1 + alpha / A; a1 = -2 * cw; a2 = 1 - alpha / A;
        } else if (b.kind === "ls") {
            const s = 2 * Math.sqrt(A) * alpha;
            b0 = A * ((A + 1) - (A - 1) * cw + s); b1 = 2 * A * ((A - 1) - (A + 1) * cw);
            b2 = A * ((A + 1) - (A - 1) * cw - s);
            a0 = (A + 1) + (A - 1) * cw + s; a1 = -2 * ((A - 1) + (A + 1) * cw);
            a2 = (A + 1) + (A - 1) * cw - s;
        } else if (b.kind === "hs") {
            const s = 2 * Math.sqrt(A) * alpha;
            b0 = A * ((A + 1) + (A - 1) * cw + s); b1 = -2 * A * ((A - 1) + (A + 1) * cw);
            b2 = A * ((A + 1) + (A - 1) * cw - s);
            a0 = (A + 1) - (A - 1) * cw + s; a1 = 2 * ((A - 1) - (A + 1) * cw);
            a2 = (A + 1) - (A - 1) * cw - s;
        } else {
            a0 = 1 + alpha; a1 = -2 * cw; a2 = 1 - alpha;
            if (b.kind === "lp") {
                b0 = (1 - cw) / 2; b1 = 1 - cw; b2 = b0;
            } else if (b.kind === "bp") {   // 0 dB at the centre
                b0 = alpha; b1 = 0; b2 = -alpha;
            } else if (b.kind === "notch") {
                b0 = 1; b1 = -2 * cw; b2 = 1;
            } else {  // hp
                b0 = (1 + cw) / 2; b1 = -(1 + cw); b2 = b0;
            }
        }
        const w = 2 * Math.PI * f / fs;
        const c1 = Math.cos(w), s1 = Math.sin(w), c2 = Math.cos(2 * w), s2 = Math.sin(2 * w);
        const nr = b0 + b1 * c1 + b2 * c2, ni = -(b1 * s1 + b2 * s2);
        const dr = a0 + a1 * c1 + a2 * c2, di = -(a1 * s1 + a2 * s2);
        return 10 * Math.log10((nr * nr + ni * ni) / (dr * dr + di * di));
    }
    function totalDb(f) {
        let sum = 0;
        for (const b of bands) sum += bandDb(b, f);
        return sum;
    }

    readonly property var curve: {
        const pts = [];
        const n = 220;
        for (let i = 0; i <= n; ++i) {
            const f = 20 * Math.pow(1000, i / n);
            const db = Math.max(-range - 3, totalDb(f));
            pts.push(Qt.point(xOf(f), yOf(db)));
        }
        return pts;
    }
    readonly property var selectedBandObj: {
        const arr = bands || [];
        for (let i = 0; i < arr.length; ++i) {
            const b = arr[i];
            if (!b) continue;
            const sn = b.n !== undefined ? b.n : i + 1;
            if (selectedSlot >= 0 ? sn === selectedSlot : i === selected)
                return b;
        }
        return null;
    }
    readonly property var selectedCurve: {
        if (!selectedBandObj) return [];
        const pts = [];
        const n = 160;
        for (let i = 0; i <= n; ++i) {
            const f = 20 * Math.pow(1000, i / n);
            const db = Math.max(-range - 3, Math.min(range + 3, bandDb(selectedBandObj, f)));
            pts.push(Qt.point(xOf(f), yOf(db)));
        }
        return pts;
    }
    readonly property var area: {
        const pts = curve.slice();
        pts.push(Qt.point(xOf(20000), yOf(0)));
        pts.push(Qt.point(xOf(20), yOf(0)));
        return pts;
    }

    // Plot background
    Rectangle {
        x: eq.padL
        width: eq.plotW
        height: eq.plotH
        color: eq.theme.graphBg
        radius: eq.theme.uiRadius === 0 ? 0 : 3
        border.width: 1
        border.color: eq.theme.graphGrid
        MouseArea {
            anchors.fill: parent
            enabled: eq.editable
            onDoubleClicked: mouse => {
                const px = eq.padL + mouse.x;
                eq.slotAdded(eq.freqOf(px), eq.dbOf(mouse.y));
            }
        }
    }

    // Grid: decades and halves, dB lines
    Repeater {
        model: [50, 100, 200, 500, 1000, 2000, 5000, 10000]
        delegate: Item {
            required property int modelData
            Rectangle {
                x: eq.xOf(parent.modelData)
                width: 1
                height: eq.plotH
                color: parent.modelData === 100 || parent.modelData === 1000 || parent.modelData === 10000
                       ? eq.theme.graphGridStrong : eq.theme.graphGrid
            }
            Text {
                x: eq.xOf(parent.modelData) - implicitWidth / 2
                y: eq.plotH + 3
                text: parent.modelData >= 1000 ? (parent.modelData / 1000) + "k" : parent.modelData
                color: eq.theme.drawerFaint
                font.family: eq.theme.fontValue
                font.pixelSize: 11
            }
        }
    }
    Repeater {
        model: [12, 6, 0, -6, -12]
        delegate: Item {
            required property int modelData
            Rectangle {
                x: eq.padL
                y: eq.yOf(parent.modelData)
                width: eq.plotW
                height: 1
                color: parent.modelData === 0 ? eq.theme.graphGridStrong : eq.theme.graphGrid
            }
            Text {
                x: eq.padL - implicitWidth - 6
                y: eq.yOf(parent.modelData) - implicitHeight / 2
                text: parent.modelData > 0 ? "+" + parent.modelData : parent.modelData < 0 ? "−" + (-parent.modelData) : "0"
                color: eq.theme.drawerFaint
                font.family: eq.theme.fontValue
                font.pixelSize: 11
            }
        }
    }

    // Optional live RTA spectrum bars rendered behind the EQ curve
    Item {
        objectName: "eqSpectrumLayer"
        visible: eq.spectrum && eq.spectrum.length > 0
        x: eq.padL
        width: eq.plotW
        height: eq.plotH
        clip: true
        Repeater {
            model: eq.spectrum ? eq.spectrum.length : 0
            delegate: Rectangle {
                required property int index
                readonly property int n: eq.spectrum ? eq.spectrum.length : 1
                readonly property real val: {
                    const raw = eq.spectrum && index < eq.spectrum.length ? Number(eq.spectrum[index]) : 0;
                    return isFinite(raw) ? Math.max(0, Math.min(1, raw)) : 0;
                }
                readonly property real bw: eq.plotW / Math.max(1, n)
                x: index * bw + 1
                width: Math.max(1, bw - 2)
                height: eq.plotH * val
                y: eq.plotH - height
                radius: eq.theme.uiRadius === 0 ? 0 : 1
                color: Qt.rgba(56 / 255, 189 / 255, 248 / 255, 0.14 + 0.22 * val)
            }
        }
    }

    // Response
    Item {
        x: eq.padL
        width: eq.plotW
        height: eq.plotH
        clip: true
        Shape {
            x: -eq.padL
            width: eq.width
            height: eq.plotH
            preferredRendererType: Shape.CurveRenderer
            ShapePath {
                strokeColor: "transparent"
                fillColor: eq.eqEnabled ? eq.theme.graphFill : Qt.alpha(eq.theme.accent, 0.05)
                PathPolyline { path: eq.area }
            }
        }
        Shape {
            x: -eq.padL
            width: eq.width
            height: eq.plotH
            preferredRendererType: Shape.CurveRenderer
            ShapePath {
                strokeColor: eq.eqEnabled ? eq.theme.graphCurve : Qt.alpha(eq.theme.graphCurve, 0.34)
                strokeWidth: 2
                fillColor: "transparent"
                joinStyle: ShapePath.RoundJoin
                PathPolyline { path: eq.curve }
            }
        }
        Shape {
            objectName: "eqSelectedBandCurve"
            visible: eq.selectedCurve.length > 1
            x: -eq.padL
            width: eq.width
            height: eq.plotH
            ShapePath {
                strokeColor: Qt.alpha(eq.theme.accentLight, eq.eqEnabled ? 0.78 : 0.32)
                strokeWidth: 1.5
                strokeStyle: ShapePath.DashLine
                dashPattern: [4, 4]
                fillColor: "transparent"
                PathPolyline { path: eq.selectedCurve }
            }
        }
    }

    // Spread handles that land on virtually the same (f, y) so both numbers remain readable (e.g. Podcast 1 & 4 at 80 Hz).
    readonly property var handlePos: {
        const base = [];
        for (let i = 0; i < bands.length; ++i) {
            const b = bands[i];
            base.push({
                x: xOf(b.f),
                y: yOf(Math.max(-range, Math.min(range, totalDb(b.f))))
            });
        }
        const used = new Array(bands.length).fill(false);
        const out = new Array(bands.length);
        for (let i = 0; i < bands.length; ++i) {
            if (used[i]) continue;
            const group = [i];
            used[i] = true;
            for (let j = i + 1; j < bands.length; ++j) {
                if (!used[j] && Math.abs(base[j].x - base[i].x) < 14 && Math.abs(base[j].y - base[i].y) < 14) {
                    group.push(j);
                    used[j] = true;
                }
            }
            const m = group.length;
            for (let r = 0; r < m; ++r) {
                const idx = group[r];
                const dx = m > 1 ? (r - (m - 1) / 2) * 18 : 0;
                const cx = Math.max(padL + 9, Math.min(width - 9, base[idx].x + dx));
                out[idx] = { x: cx, y: base[idx].y, dx: cx - base[idx].x };
            }
        }
        return out;
    }

    // Band handles on the curve; the selected one is filled amber.
    Repeater {
        model: eq.bands.length
        delegate: Rectangle {
            id: handle
            required property int index
            readonly property var band: eq.bands[index]
            readonly property int slotN: band && band.n !== undefined ? band.n : index + 1
            readonly property var pos: eq.handlePos[index] || { x: 0, y: 0, dx: 0 }
            readonly property bool sel: (eq.selectedSlot >= 0 ? slotN === eq.selectedSlot : index === eq.selected)
            width: sel ? 18 : 15
            height: width
            radius: width / 2
            x: pos.x - width / 2
            y: pos.y - height / 2
            opacity: eq.eqEnabled ? 1.0 : 0.48
            color: sel ? eq.theme.accent : eq.theme.graphBg
            border.width: eq.editable && hArea.containsMouse ? 2 : 1.5
            border.color: sel || (eq.editable && hArea.containsMouse) ? eq.theme.accentLight : eq.theme.accent
            Text {
                anchors.centerIn: parent
                text: handle.slotN
                color: handle.sel ? "#0B0906" : eq.theme.accent
                font.family: eq.theme.fontValue
                font.pixelSize: 10
                font.bold: true
            }
            MouseArea {
                id: hArea
                property bool dragging: false
                property bool moved: false
                property bool dblHandled: false
                property real dragOffsetX: 0
                property real dragStartY: 0
                property real dragStartGain: 0
                property real lastFreq: 1000
                property real lastGain: 0
                property real lastQ: 0.7
                property real wheelAccum: 0
                anchors.fill: parent
                anchors.margins: eq.editable ? -4 : 0
                enabled: eq.editable
                hoverEnabled: eq.editable
                preventStealing: true
                acceptedButtons: Qt.LeftButton | Qt.RightButton
                cursorShape: eq.editable ? (dragging ? Qt.ClosedHandCursor : Qt.OpenHandCursor) : Qt.ArrowCursor
                onEntered: {
                    if (!handle.band || eq.draggedSlot >= 0) return;
                    eq.hoveredSlot = handle.slotN;
                    eq.activeFreq = handle.band.f || 1000;
                    eq.activeGain = handle.band.g || 0;
                    eq.activeQ = handle.band.q || 0.7;
                    eq.activeKind = handle.band.kind || "pk";
                }
                onExited: {
                    if (eq.hoveredSlot === handle.slotN && eq.draggedSlot < 0)
                        eq.hoveredSlot = -1;
                }
                onPressed: mouse => {
                    if (!handle.band) return;
                    if (mouse.button === Qt.RightButton) {
                        eq.bandToggled(handle.slotN);
                        mouse.accepted = true;
                        return;
                    }
                    const p = hArea.mapToItem(eq, mouse.x, mouse.y);
                    dblHandled = false;
                    dragging = true;
                    moved = false;
                    lastFreq = handle.band.f || 1000;
                    lastGain = handle.band.g || 0;
                    lastQ = handle.band.q || 0.7;
                    dragOffsetX = p.x - eq.xOf(lastFreq);
                    dragStartY = p.y;
                    dragStartGain = lastGain;
                    eq.draggedSlot = handle.slotN;
                    eq.hoveredSlot = handle.slotN;
                    eq.activeFreq = lastFreq;
                    eq.activeGain = lastGain;
                    eq.activeQ = lastQ;
                    eq.activeKind = handle.band.kind || "pk";
                    eq.bandSelected(handle.slotN);
                }
                onPositionChanged: mouse => {
                    if (!dragging || dblHandled || !handle.band) return;
                    const p = hArea.mapToItem(eq, mouse.x, mouse.y);
                    const nf = eq.freqOf(p.x - dragOffsetX);
                    const deltaDb = -(p.y - dragStartY) / Math.max(1, eq.plotH) * (2 * eq.range);
                    const ng = eq.isShaped(handle.band.kind)
                        ? Math.round(Math.max(-eq.range, Math.min(eq.range, dragStartGain + deltaDb)) * 10) / 10
                        : dragStartGain;
                    if (Math.abs(nf - lastFreq) >= 1 || Math.abs(ng - lastGain) >= 0.05) {
                        moved = true;
                        lastFreq = nf;
                        lastGain = ng;
                        eq.activeFreq = nf;
                        eq.activeGain = ng;
                        eq.activeQ = lastQ;
                        eq.bandEdited(handle.slotN, nf, ng, lastQ);
                    }
                }
                onDoubleClicked: mouse => {
                    if (!handle.band || mouse.button !== Qt.LeftButton) return;
                    if (!eq.isShaped(handle.band.kind)) return;
                    dblHandled = true;
                    dragging = false;
                    moved = false;
                    const f0 = handle.band.f || 1000;
                    const q0 = handle.band.q || 0.7;
                    lastFreq = f0;
                    lastGain = 0;
                    lastQ = q0;
                    eq.draggedSlot = -1;
                    eq.activeFreq = f0;
                    eq.activeGain = 0;
                    eq.activeQ = q0;
                    eq.bandEdited(handle.slotN, f0, 0, q0);
                    eq.bandCommitted(handle.slotN, f0, 0, q0);
                    mouse.accepted = true;
                }
                onReleased: mouse => {
                    if (dblHandled) {
                        dblHandled = false;
                        dragging = false;
                        if (eq.draggedSlot === handle.slotN) eq.draggedSlot = -1;
                        return;
                    }
                    if (!dragging) return;
                    dragging = false;
                    if (eq.draggedSlot === handle.slotN) eq.draggedSlot = -1;
                    if (!containsMouse && eq.hoveredSlot === handle.slotN) eq.hoveredSlot = -1;
                    if (moved)
                        eq.bandCommitted(handle.slotN, lastFreq, lastGain, lastQ);
                }
                onCanceled: {
                    dblHandled = false;
                    dragging = false;
                    if (eq.draggedSlot === handle.slotN) eq.draggedSlot = -1;
                    if (eq.hoveredSlot === handle.slotN) eq.hoveredSlot = -1;
                }
                onWheel: wheel => {
                    if (!handle.band) return;
                    wheelAccum += wheel.angleDelta.y;
                    const notches = wheelAccum >= 0 ? Math.floor(wheelAccum / 120) : Math.ceil(wheelAccum / 120);
                    if (notches !== 0) {
                        wheelAccum -= notches * 120;
                        const curQ = handle.band.q || 0.7;
                        const nq = Math.max(0.3, Math.min(8.0, Math.round((curQ + notches * 0.15) * 100) / 100));
                        const f0 = handle.band.f || 1000;
                        const g0 = handle.band.g || 0;
                        if (Math.abs(nq - curQ) >= 0.01) {
                            eq.activeFreq = f0;
                            eq.activeGain = g0;
                            eq.activeQ = nq;
                            eq.activeKind = handle.band.kind || "pk";
                            eq.bandEdited(handle.slotN, f0, g0, nq);
                            eq.bandCommitted(handle.slotN, f0, g0, nq);
                        }
                    }
                    wheel.accepted = true;
                }
            }
        }
    }

    // Hover / drag readout pill inside plot area
    Rectangle {
        id: readoutPill
        objectName: "eqReadoutPill"
        visible: eq.draggedSlot >= 0 || eq.hoveredSlot >= 0
        z: 5
        readonly property int slotShown: eq.draggedSlot >= 0 ? eq.draggedSlot : eq.hoveredSlot
        readonly property bool alignRight: eq.xOf(eq.activeFreq) < eq.padL + eq.plotW * 0.45
        x: alignRight ? (eq.width - width - 6) : (eq.padL + 6)
        y: 6
        width: readoutText.implicitWidth + 12
        height: 20
        radius: eq.theme.uiRadius === 0 ? 0 : 4
        color: Qt.alpha(eq.theme.menuBg, 0.9)
        border.width: 1
        border.color: Qt.alpha(eq.theme.accent, 0.65)
        Text {
            id: readoutText
            anchors.centerIn: parent
            text: "#" + readoutPill.slotShown + " · " + eq.fmtReadout(eq.activeFreq, eq.activeGain, eq.activeQ, eq.activeKind)
            color: eq.theme.accentLight
            font.family: eq.theme.fontValue
            font.pixelSize: 11
            font.bold: true
            font.features: { "tnum": 1 }
        }
    }
}
