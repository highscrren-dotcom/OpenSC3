import QtQuick
import QtQuick.Shapes

// ELECTRIC drawer: pitch correction ("autotune", node 0x86).
// Clickable 12-note wheel + "X · Хроматический" button, snap mode (n/u/l),
// interactive accuracy slider (0..10), live response curve, ~93% DSP load warning.
Drawer {
    id: drawer
    required property QtObject sc3

    function t(k, fallback) {
        void(drawer.sc3.lang);
        const s = drawer.sc3 && drawer.sc3.tr ? drawer.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }

    title: t("electric.title", "ELECTRIC")
    subtitle: t("electric.subtitle", "Автотюн")
    collapseText: t("common.collapse", "Свернуть")
    bodyHeight: 286

    // Physical chassis silkscreen labels kept English (BRIEF.md #10).
    readonly property var notes: ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
    readonly property var noteWriteCodes: ["C", "d", "D", "e", "E", "F", "g", "G", "a", "A", "b", "B"]
    function noteName(idx) {
        if (idx < 0 || idx >= notes.length) return "";
        return t("electric.note_name." + idx, notes[idx]);
    }
    readonly property var scales: ({
        major: { steps: [0, 2, 4, 5, 7, 9, 11], name: t("electric.scale.major", "мажор"), of: t("electric.scale.major_of", "мажора") },
        minor: { steps: [0, 2, 3, 5, 7, 8, 10], name: t("electric.scale.minor", "минор"), of: t("electric.scale.minor_of", "минора") },
        chromatic: { steps: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11], name: t("electric.scale.chromatic", "все 12 нот"), of: "" }
    })

    readonly property var dsp: sc3.dsp || ({})
    readonly property var autotune: dsp.autotune || null
    readonly property bool isFull: sc3.connected && !sc3.frozen && sc3.writeTier === "dsp_full"
    readonly property bool keyKnown: !(sc3.unknown && sc3.unknown.electricKey === true)
    readonly property string activeKeyCode: autotune && autotune.keyCode ? autotune.keyCode : ""
    readonly property bool chromaticOn: activeKeyCode === "X"
    readonly property int keyIndex: chromaticOn ? -1
        : activeKeyCode !== "" ? noteWriteCodes.indexOf(activeKeyCode)
        : (keyKnown ? notes.indexOf(sc3.electricKey) : -1)
    readonly property bool keyOff: autotune && autotune.on === false ? true : (keyKnown && sc3.electricKey === "" && !chromaticOn)
    readonly property string activeScale: autotune && scales[autotune.scale] ? autotune.scale : (chromaticOn ? "chromatic" : "major")
    readonly property string activeSnap: autotune && autotune.snap ? autotune.snap : "n"
    readonly property int activeAccuracy: autotune && autotune.accuracy !== undefined ? Number(autotune.accuracy) : 8
    property bool _wasConnected: false

    note: drawer.t("electric.note", "Нагрузка DSP ~93 % · сверка нот панели и SDK вне эфира")

    Component.onCompleted: {
        drawer._wasConnected = !!(sc3 && sc3.connected);
        if (drawer._wasConnected && sc3 && sc3.requestSectionNodes && (!autotune || autotune.keyCode === undefined))
            sc3.requestSectionNodes("electric");
    }
    Connections {
        target: drawer.sc3
        function onConnectedChanged() {
            const now = !!drawer.sc3.connected;
            if (now && !drawer._wasConnected && drawer.sc3.requestSectionNodes)
                drawer.sc3.requestSectionNodes("electric");
            drawer._wasConnected = now;
        }
    }

    function sendPatch(changes) {
        if (!isFull || !sc3 || !sc3.patchParams) return;
        sc3.patchParams(changes);
    }
    function scaleOf() { return scales[activeScale] || scales.major; }
    function inScale(i) {
        if (chromaticOn) return true;
        const sc = scaleOf();
        return keyIndex >= 0 && sc.steps.indexOf((i - keyIndex + 12) % 12) >= 0;
    }
    function keyLine() {
        if (chromaticOn)
            return t("electric.key_sdk_tag", "{label} · SDK {sdk}")
                .replace("{label}", t("electric.scale.chromatic", "хроматический"))
                .replace("{sdk}", "X");
        const sc = scaleOf();
        if (keyIndex < 0) return "";
        return t("electric.key_sdk_tag", "{label} · SDK {sdk}")
            .replace("{label}", noteName(keyIndex) + " " + sc.name)
            .replace("{sdk}", noteWriteCodes[keyIndex]);
    }
    function scaleLine() {
        if (chromaticOn)
            return t("electric.scale_line_chromatic", "Голос подтягивается к ближайшей из 12 нот.");
        if (keyIndex < 0)
            return keyOff ? t("electric.off", "ELECTRIC выключен") : t("electric.unknown", "Тональность неизвестна");
        const sc = scaleOf();
        return t("electric.scale_line_note", "Голос подтягивается к нотам {key} {scale} (SDK {sdk}).")
            .replace("{key}", noteName(keyIndex))
            .replace("{scale}", sc.of || sc.name)
            .replace("{sdk}", noteWriteCodes[keyIndex]);
    }
    readonly property string keyPending: !autotune ? t("common.later", "Загрузка…")
                                       : keyOff ? t("electric.off", "ELECTRIC выключен")
                                       : t("electric.unknown", "Тональность неизвестна")

    component Label: Text {
        color: drawer.theme.drawerDim
        font.family: drawer.theme.fontUi
        font.pixelSize: drawer.ts - 1
    }

    Row {
        id: cards
        height: drawer.bodyHeight
        spacing: 14
        readonly property real inner: drawer.innerWidth - 3 * spacing

        // Key wheel + Chromatic X button --------------------------------------
        Card {
            id: keyCard
            theme: drawer.theme
            width: cards.inner * 0.24
            height: cards.height
            title: drawer.t("electric.key", "Тональность")
            badge: !drawer.keyKnown && !drawer.autotune ? ""
                 : drawer.keyOff ? drawer.t("common.off", "выкл") : drawer.t("common.on", "вкл")
            badgeOn: !drawer.keyOff
            badgeInteractive: drawer.isFull && !!drawer.autotune
            onBadgeClicked: drawer.sendPatch([["autotune.on", drawer.keyOff ? "on" : "off"]])

            Item {
                Item {
                    id: wheel
                    readonly property real r: Math.min(width, height) / 2 - 14
                    readonly property bool scaleShown: drawer.autotune !== null && (drawer.keyIndex >= 0 || drawer.chromaticOn)
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: Math.min(parent.width, parent.height - 34)
                    height: width
                    readonly property real cx: width / 2
                    readonly property real cy: height / 2

                    Rectangle {
                        x: wheel.cx - wheel.r
                        y: wheel.cy - wheel.r
                        width: 2 * wheel.r
                        height: width
                        radius: wheel.r
                        color: "transparent"
                        border.width: 1
                        border.color: drawer.theme.graphGridStrong
                    }
                    Repeater {
                        model: 12
                        delegate: Rectangle {
                            id: note
                            required property int index
                            readonly property real a: index / 12 * 2 * Math.PI
                            readonly property bool sel: !drawer.chromaticOn && index === drawer.keyIndex
                            readonly property bool inKey: drawer.inScale(index)
                            readonly property bool out: wheel.scaleShown && !inKey
                            width: sel ? 28 : 22
                            height: width
                            radius: width / 2
                            x: wheel.cx + Math.sin(a) * wheel.r - width / 2
                            y: wheel.cy - Math.cos(a) * wheel.r - height / 2
                            color: sel ? drawer.theme.accent
                                 : noteArea.containsMouse && drawer.isFull ? drawer.theme.menuHover
                                 : out ? drawer.theme.drawerCard : drawer.theme.graphBg
                            border.width: 1
                            border.color: note.activeFocus ? drawer.theme.accent
                                        : sel ? drawer.theme.accentLight
                                        : inKey ? drawer.theme.drawerDim : drawer.theme.drawerCardEdge
                            activeFocusOnTab: drawer.isFull
                            Accessible.role: Accessible.Button
                            Accessible.name: drawer.notes[note.index] + " (SDK " + drawer.noteWriteCodes[note.index] + ")"
                            Keys.onReturnPressed: event => {
                                if (drawer.isFull) drawer.sendPatch([["autotune.key", drawer.noteWriteCodes[note.index]], ["autotune.on", "on"]]);
                                event.accepted = true;
                            }
                            Keys.onSpacePressed: event => {
                                if (drawer.isFull) drawer.sendPatch([["autotune.key", drawer.noteWriteCodes[note.index]], ["autotune.on", "on"]]);
                                event.accepted = true;
                            }
                            Text {
                                anchors.centerIn: parent
                                text: drawer.notes[note.index]
                                color: note.sel ? "#141414" : note.inKey ? drawer.theme.drawerText
                                     : note.out ? drawer.theme.drawerFaint : drawer.theme.drawerDim
                                font.family: drawer.theme.fontPrint
                                font.pixelSize: 11
                                font.bold: note.sel
                            }
                            MouseArea {
                                id: noteArea
                                anchors.fill: parent
                                enabled: drawer.isFull
                                hoverEnabled: drawer.isFull
                                cursorShape: drawer.isFull ? Qt.PointingHandCursor : Qt.ArrowCursor
                                onClicked: drawer.sendPatch([
                                    ["autotune.key", drawer.noteWriteCodes[note.index]],
                                    ["autotune.on", "on"]
                                ])
                            }
                        }
                    }
                    Column {
                        anchors.centerIn: parent
                        spacing: 0
                        Text {
                            readonly property bool off: drawer.keyIndex < 0 && !drawer.chromaticOn
                            anchors.horizontalCenter: parent.horizontalCenter
                            text: drawer.chromaticOn ? "X"
                                : drawer.keyIndex >= 0 ? drawer.notes[drawer.keyIndex]
                                : drawer.keyOff ? drawer.t("common.off", "выкл") : "?"
                            color: off ? drawer.theme.drawerDim : drawer.theme.drawerText
                            font.family: drawer.keyOff ? drawer.theme.fontUi : drawer.theme.fontPrint
                            font.pixelSize: drawer.keyOff ? drawer.ts + 4 : 30
                            font.bold: !off
                        }
                        Label {
                            visible: text !== ""
                            anchors.horizontalCenter: parent.horizontalCenter
                            font.pixelSize: 11
                            text: drawer.keyLine()
                        }
                    }
                }
                // Highlighted X · Chromatic button
                Rectangle {
                    y: parent.height - height
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: parent.width
                    height: 28
                    radius: drawer.theme.uiRadius === 0 ? 0 : 5
                    color: drawer.chromaticOn ? Qt.alpha(drawer.theme.accent, 0.22)
                         : chromArea.containsMouse && drawer.isFull ? drawer.theme.menuHover : drawer.theme.graphBg
                    border.width: drawer.chromaticOn || activeFocus ? 1.5 : 1
                    border.color: drawer.chromaticOn || activeFocus ? drawer.theme.accent : Qt.alpha(drawer.theme.accent, 0.5)
                    activeFocusOnTab: drawer.isFull
                    Accessible.role: Accessible.Button
                    Accessible.name: drawer.t("electric.key.X", "X · Хроматический")
                    Keys.onReturnPressed: event => {
                        if (drawer.isFull) drawer.sendPatch([["autotune.key", "X"], ["autotune.on", "on"]]);
                        event.accepted = true;
                    }
                    Keys.onSpacePressed: event => {
                        if (drawer.isFull) drawer.sendPatch([["autotune.key", "X"], ["autotune.on", "on"]]);
                        event.accepted = true;
                    }
                    Text {
                        anchors.centerIn: parent
                        text: drawer.t("electric.key.X", "X · Хроматический")
                        color: drawer.chromaticOn ? drawer.theme.accent : drawer.theme.drawerText
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - 1
                        font.bold: drawer.chromaticOn
                    }
                    MouseArea {
                        id: chromArea
                        anchors.fill: parent
                        enabled: drawer.isFull
                        hoverEnabled: drawer.isFull
                        cursorShape: drawer.isFull ? Qt.PointingHandCursor : Qt.ArrowCursor
                        onClicked: drawer.sendPatch([["autotune.key", "X"], ["autotune.on", "on"]])
                    }
                }
            }
        }

        // Snap mode + Scale keyboard ------------------------------------------
        Card {
            id: scaleCard
            theme: drawer.theme
            width: cards.inner * 0.22
            height: cards.height
            title: drawer.t("electric.snap", "Привязка")
            ready: drawer.autotune !== null

            Item {
                Row {
                    id: seg
                    width: parent.width
                    height: 32
                    Repeater {
                        model: [
                            { code: "n", label: drawer.t("electric.snap_short.n", "Ближ. (n)") },
                            { code: "u", label: drawer.t("electric.snap_short.u", "Вверх (u)") },
                            { code: "l", label: drawer.t("electric.snap_short.l", "Вниз (l)") }
                        ]
                        delegate: Rectangle {
                            id: snapBtn
                            required property var modelData
                            readonly property bool on: modelData.code === drawer.activeSnap
                            width: seg.width / 3
                            height: seg.height
                            color: on ? Qt.alpha(drawer.theme.accent, 0.16)
                                 : (snapArea.containsMouse || snapBtn.activeFocus) && drawer.isFull ? drawer.theme.menuHover
                                 : drawer.theme.graphBg
                            border.width: 1
                            border.color: on || snapBtn.activeFocus ? drawer.theme.accent : drawer.theme.drawerCardEdge
                            activeFocusOnTab: drawer.isFull
                            Accessible.role: Accessible.Button
                            Accessible.name: snapBtn.modelData.label
                            Keys.onReturnPressed: event => {
                                if (drawer.isFull) drawer.sendPatch([["autotune.snap", snapBtn.modelData.code]]);
                                event.accepted = true;
                            }
                            Keys.onSpacePressed: event => {
                                if (drawer.isFull) drawer.sendPatch([["autotune.snap", snapBtn.modelData.code]]);
                                event.accepted = true;
                            }
                            Text {
                                anchors.centerIn: parent
                                text: parent.modelData.label
                                color: parent.on ? drawer.theme.accent : drawer.theme.drawerText
                                font.family: drawer.theme.fontUi
                                font.pixelSize: drawer.ts - 1.5
                                font.bold: parent.on
                            }
                            MouseArea {
                                id: snapArea
                                anchors.fill: parent
                                enabled: drawer.isFull
                                hoverEnabled: drawer.isFull
                                cursorShape: drawer.isFull ? Qt.PointingHandCursor : Qt.ArrowCursor
                                onClicked: drawer.sendPatch([["autotune.snap", parent.modelData.code]])
                            }
                        }
                    }
                }

                Item {
                    id: kb
                    y: 48
                    width: parent.width
                    height: 92
                    readonly property real ww: width / 7
                    readonly property var whites: [0, 2, 4, 5, 7, 9, 11]
                    readonly property var blacks: [[1, 1], [3, 2], [6, 4], [8, 5], [10, 6]]
                    Repeater {
                        model: kb.whites
                        delegate: Rectangle {
                            required property int modelData
                            required property int index
                            readonly property bool on: drawer.inScale(modelData)
                            x: index * kb.ww
                            width: kb.ww - 2
                            height: kb.height
                            radius: 2
                            color: on ? "#e9e9e9" : "#7a7a7a"
                            border.width: 1
                            border.color: "#101010"
                            Rectangle {
                                visible: parent.on
                                anchors.horizontalCenter: parent.horizontalCenter
                                y: parent.height - 16
                                width: 8
                                height: 8
                                radius: 4
                                color: drawer.theme.accent
                            }
                        }
                    }
                    Repeater {
                        model: kb.blacks
                        delegate: Rectangle {
                            required property var modelData
                            readonly property bool on: drawer.inScale(modelData[0])
                            x: modelData[1] * kb.ww - width / 2 - 1
                            width: kb.ww * 0.6
                            height: kb.height * 0.6
                            radius: 2
                            color: on ? "#5a5a5a" : "#151515"
                            border.width: 1
                            border.color: "#000000"
                        }
                    }
                }
                Label {
                    y: 152
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.scaleLine()
                    font.pixelSize: drawer.ts - 2
                    lineHeight: 1.15
                }
            }
        }

        // Accuracy (0..10) ---------------------------------------------------
        Card {
            id: speedCard
            theme: drawer.theme
            width: cards.inner * 0.2
            height: cards.height
            title: drawer.t("electric.accuracy", "Точность")
            ready: drawer.autotune !== null

            Item {
                Text {
                    text: drawer.autotune && drawer.autotune.accuracy !== undefined
                          ? (drawer.activeAccuracy + " / 10")
                          : (drawer.autotune && drawer.autotune.speed ? drawer.autotune.speed.value : "—")
                    color: drawer.theme.drawerText
                    font.family: drawer.theme.fontValue
                    font.pixelSize: drawer.ts + 12
                    font.bold: true
                }
                Label {
                    y: 38
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.t("electric.accuracy_desc", "Чем выше точность, тем жёстче привязка к нотам.")
                    font.pixelSize: drawer.ts - 2
                    lineHeight: 1.15
                }
                ParamRow {
                    y: 96
                    theme: drawer.theme
                    width: parent.width
                    label: drawer.t("electric.accuracy", "Точность")
                    value: String(drawer.activeAccuracy)
                    interactive: drawer.isFull
                    minVal: 0; maxVal: 10; step: 1
                    rawValue: drawer.activeAccuracy
                    fraction: drawer.activeAccuracy / 10
                    onValueCommitted: v => drawer.sendPatch([["autotune.accuracy", Math.round(v)]])
                }
                Label {
                    visible: !drawer.isFull
                    y: 150
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.sc3.writeTier !== "dsp_full"
                          ? drawer.t("tier.blocked", "Требуется уровень «{tier}»").replace("{tier}", "dsp_full")
                          : ""
                    color: drawer.theme.accent
                    font.pixelSize: drawer.ts - 2
                }
                Text {
                    y: parent.height - implicitHeight
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.t("electric.cpu_warning", "Автотюн занимает ~93 % CPU DSP и отключает Pitch/VC.")
                    color: drawer.theme.accent
                    opacity: 0.85
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2.2
                    lineHeight: 1.15
                }
            }
        }

        // Response graph ------------------------------------------------------
        Card {
            id: curveCard
            theme: drawer.theme
            width: cards.inner * 0.34
            height: cards.height
            title: drawer.t("electric.preview_title", "Как это звучит")
            ready: drawer.autotune !== null && (drawer.keyIndex >= 0 || drawer.chromaticOn)
            pendingText: drawer.keyPending

            Item {
                Item {
                    id: plot
                    readonly property real padL: 26
                    readonly property real padB: 16
                    width: parent.width
                    height: parent.height - 2
                    readonly property real pw: width - padL
                    readonly property real ph: height - padB
                    readonly property int lo: -1
                    readonly property int hi: 9
                    function px(t) { return padL + pw * t / 2.0; }
                    function py(s) { return ph * (1 - (s - lo) / (hi - lo)); }

                    readonly property var sung: {
                        const seg = [[0.0, 0.3], [0.45, 4.25], [0.95, 6.7], [1.45, 4.2]];
                        const pts = [];
                        for (let i = 0; i <= 200; ++i) {
                            const t = i / 100;
                            let k = 0;
                            while (k < seg.length - 1 && t >= seg[k + 1][0]) ++k;
                            const prev = k > 0 ? seg[k - 1][1] : seg[0][1];
                            const u = Math.min(1, (t - seg[k][0]) / 0.12);
                            const vib = 0.2 * Math.sin(t * 2 * Math.PI * 5.5) + 0.06 * Math.sin(t * 13.1);
                            pts.push({ t: t, s: prev + (seg[k][1] - prev) * u + vib });
                        }
                        return pts;
                    }
                    readonly property var lanes: {
                        const out = [];
                        for (let s = lo + 1; s <= hi; ++s)
                            if (drawer.inScale((s + 12) % 12))
                                out.push([s, drawer.notes[(s + 12) % 12]]);
                        return out;
                    }
                    function snap(s) {
                        if (!lanes.length) return s;
                        if (drawer.activeSnap === "u") {
                            for (const n of lanes) if (n[0] >= s) return n[0];
                            return lanes[lanes.length - 1][0];
                        }
                        if (drawer.activeSnap === "l") {
                            let best = lanes[0][0];
                            for (const n of lanes) if (n[0] <= s) best = n[0];
                            return best;
                        }
                        let best = lanes[0][0];
                        for (const n of lanes) if (Math.abs(n[0] - s) < Math.abs(best - s)) best = n[0];
                        return best;
                    }
                    // Accuracy 0..10 (or mock speedMs) maps to pull coefficient
                    readonly property real speedMs: drawer.autotune && drawer.autotune.speedMs !== undefined
                        ? drawer.autotune.speedMs
                        : Math.max(5, (10 - drawer.activeAccuracy) * 20)
                    readonly property real pull: speedMs > 0 ? 1 - Math.pow(0.45, 20 / speedMs) : 1
                    readonly property var sungPath: sung.map(p => Qt.point(px(p.t), py(p.s)))
                    readonly property var fixedPath: {
                        const pts = [];
                        let cur = sung[0].s;
                        for (const p of sung) {
                            cur += (snap(p.s) - cur) * pull;
                            pts.push(Qt.point(px(p.t), py(cur)));
                        }
                        return pts;
                    }

                    Rectangle {
                        x: plot.padL
                        width: plot.pw
                        height: plot.ph
                        radius: 3
                        color: drawer.theme.graphBg
                        border.width: 1
                        border.color: drawer.theme.graphGrid
                    }
                    Repeater {
                        model: plot.lanes
                        delegate: Item {
                            required property var modelData
                            Rectangle {
                                x: plot.padL
                                y: plot.py(parent.modelData[0])
                                width: plot.pw
                                height: 1
                                color: drawer.theme.graphGridStrong
                            }
                            Text {
                                x: plot.padL - implicitWidth - 6
                                y: plot.py(parent.modelData[0]) - implicitHeight / 2
                                text: parent.modelData[1]
                                color: drawer.theme.drawerFaint
                                font.family: drawer.theme.fontPrint
                                font.pixelSize: 10
                            }
                        }
                    }
                    Shape {
                        anchors.fill: parent
                        preferredRendererType: Shape.CurveRenderer
                        ShapePath {
                            strokeColor: drawer.theme.drawerDim
                            strokeWidth: 1.5
                            strokeStyle: ShapePath.DashLine
                            dashPattern: [2, 2]
                            fillColor: "transparent"
                            PathPolyline { path: plot.sungPath }
                        }
                        ShapePath {
                            strokeColor: drawer.theme.graphCurve
                            strokeWidth: 2.2
                            fillColor: "transparent"
                            joinStyle: ShapePath.RoundJoin
                            PathPolyline { path: plot.fixedPath }
                        }
                    }
                    Row {
                        x: plot.padL
                        y: plot.ph + 2
                        spacing: 14
                        Row {
                            spacing: 5
                            Rectangle { width: 14; height: 2; y: 6; color: drawer.theme.drawerDim }
                            Label { text: drawer.t("electric.legend_sung", "как спето"); font.pixelSize: 11 }
                        }
                        Row {
                            spacing: 5
                            Rectangle { width: 14; height: 2; y: 6; color: drawer.theme.graphCurve }
                            Label { text: drawer.t("electric.legend_corrected", "после автотюна"); font.pixelSize: 11 }
                        }
                    }
                    Label {
                        anchors.right: parent.right
                        y: plot.ph + 2
                        text: drawer.t("electric.legend_2s", "2 с")
                        font.pixelSize: 11
                    }
                }
            }
        }
    }
}
