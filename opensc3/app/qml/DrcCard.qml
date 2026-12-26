import QtQuick

// Reusable DRC editor card for drc_mon (0x9E), drc_music (0x9D), and drc_rec (0x9F).
// Enforces exact GroupParam word counts required by write.py:
//   - *.q       -> 2 words [q1, q2]
//   - *.pregain -> 2 words [pregain1, pregain2] (displays "−∞" for null / raw 0)
//   - *.threshold / *.ratio / *.attack / *.release -> 3 words [L, M, H]
Card {
    id: root
    required property QtObject sc3
    required property string prefix      // "drc_mon" | "drc_music" | "drc_rec"
    property var drcData: null
    property bool editable: false
    property string noteText: ""
    property string pendingNoteText: ""
    property bool useExternalCommit: false
    signal paramsRequested(var changes)

    property int bandIndex: 0            // 0 = L, 1 = M, 2 = H

    function t(k, fallback) {
        void(root.sc3.lang);
        const s = root.sc3 && root.sc3.tr ? root.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }
    readonly property bool isEn: root.sc3 && root.sc3.lang === "en"
    readonly property real ts: root.theme.uiTextSize

    function fmtNum(v, digits) {
        const s = Number(v || 0).toFixed(digits);
        return isEn ? s : s.replace(".", ",");
    }
    function dB(v) {
        const num = Number(v || 0);
        const sign = num > 0.05 ? "+" : num < -0.05 ? "−" : "";
        return sign + fmtNum(Math.abs(num), 1) + " " + t("eq.unit.db", isEn ? "dB" : "дБ");
    }
    function fmtHz(f) {
        const n = Math.round(Number(f || 0));
        return n >= 1000
            ? fmtNum(n / 1000, n % 1000 ? 1 : 0) + " " + t("eq.unit.khz", isEn ? "kHz" : "кГц")
            : n + " " + t("eq.unit.hz", isEn ? "Hz" : "Гц");
    }
    function clamp(v, lo, hi) {
        return Math.max(lo, Math.min(hi, v));
    }
    function vec2(arr, fallback, lo, hi) {
        const out = [fallback, fallback];
        if (arr && arr.length !== undefined) {
            for (let i = 0; i < 2; ++i) {
                const raw = i < arr.length ? Number(arr[i]) : fallback;
                out[i] = isFinite(raw) ? clamp(raw, lo, hi) : fallback;
            }
        }
        return out;
    }
    function vec3(arr, fallback, lo, hi) {
        const out = [fallback, fallback, fallback];
        if (arr && arr.length !== undefined) {
            for (let i = 0; i < 3; ++i) {
                const raw = i < arr.length ? Number(arr[i]) : fallback;
                out[i] = isFinite(raw) ? clamp(raw, lo, hi) : fallback;
            }
        }
        return out;
    }
    function pregainIsInf(d, idx) {
        if (!d) return false;
        if (d.raw && d.raw.pregain && d.raw.pregain.length > idx && Number(d.raw.pregain[idx]) === 0)
            return true;
        if (!d.pregain || d.pregain.length <= idx)
            return true;
        const v = d.pregain[idx];
        return v === null || v === undefined || !isFinite(Number(v));
    }
    function pregainDisplay(d, idx) {
        if (pregainIsInf(d, idx))
            return t("drc.neg_inf", "−∞");
        return dB(d.pregain[idx]);
    }
    function pregainSliderVal(d, idx) {
        if (pregainIsInf(d, idx))
            return -20;
        return clamp(Number(d.pregain[idx]), -20, 6);
    }
    function pregainWriteElem(d, idx) {
        // q12(-80) == 0 preserves raw 0 (-inf) on the untouched channel when editing the other word.
        if (pregainIsInf(d, idx))
            return -80;
        return clamp(Math.round(Number(d.pregain[idx]) * 2) / 2, -20, 6);
    }
    function emitParams(changes) {
        if (!changes || changes.length === 0) return;
        if (root.useExternalCommit)
            root.paramsRequested(changes);
        else if (root.sc3 && root.sc3.patchParams)
            root.sc3.patchParams(changes);
    }

    ready: root.drcData !== null && root.drcData.threshold !== undefined
    badge: ready && root.drcData.on === false ? root.t("drc.off", "выкл") : root.t("drc.on", "вкл")
    badgeOn: root.drcData ? root.drcData.on !== false : false
    badgeInteractive: root.editable && ready
    pendingText: root.t("common.later", "Загрузка…")
    pendingNote: root.pendingNoteText
    onBadgeClicked: {
        if (!root.editable || !root.drcData) return;
        root.emitParams([[root.prefix + ".on", root.drcData.on === false ? "on" : "off"]]);
    }

    component SegBtn: Rectangle {
        property string text: ""
        property bool activeBtn: false
        property bool enabledBtn: true
        signal clicked()
        implicitHeight: 22
        radius: root.theme.uiRadius === 0 ? 0 : 4
        opacity: enabledBtn ? 1 : 0.45
        color: activeBtn ? Qt.alpha(root.theme.accent, 0.2)
             : segArea.containsMouse && enabledBtn ? root.theme.menuHover : root.theme.graphBg
        border.width: 1
        border.color: activeBtn ? root.theme.accent : root.theme.drawerCardEdge
        Text {
            anchors.centerIn: parent
            text: parent.text
            color: parent.activeBtn ? root.theme.accent : root.theme.drawerText
            font.family: root.theme.fontValue
            font.pixelSize: root.ts - 2
            font.bold: parent.activeBtn
        }
        MouseArea {
            id: segArea
            anchors.fill: parent
            enabled: parent.enabledBtn
            hoverEnabled: true
            cursorShape: parent.enabledBtn ? Qt.PointingHandCursor : Qt.ArrowCursor
            onClicked: parent.clicked()
        }
    }

    Item {
        id: body
        readonly property real noteReserve: root.noteText !== "" ? (noteLbl.implicitHeight + 6) : 0

        Flickable {
            width: parent.width
            height: Math.max(80, parent.height - body.noteReserve)
            contentWidth: width
            contentHeight: col.implicitHeight
            clip: true

            Column {
                id: col
                width: parent.width
                spacing: 4
                readonly property var d: root.drcData
                readonly property int bi: root.bandIndex
                readonly property string bTag: bi === 0 ? "L" : bi === 1 ? "M" : "H"
                readonly property var qVals: root.vec2(d.q, 0.7, 0.3, 8.0)
                readonly property var thrVals: root.vec3(d.threshold, -20, -80, 0)
                readonly property var ratVals: root.vec3(d.ratio, 2, 1, 100)
                readonly property var atkVals: root.vec3(d.attack, 10, 1, 500)
                readonly property var relVals: root.vec3(d.release, 100, 10, 2000)

                // Crossover frequency (0..20000 Hz)
                ParamRow {
                    objectName: root.prefix + "FcRow"
                    theme: root.theme
                    width: parent.width
                    label: root.t("drc.fc", "Частота раздела")
                    value: root.fmtHz(col.d.fc !== undefined ? col.d.fc : 0)
                    valueFormatter: v => root.fmtHz(v)
                    interactive: root.editable
                    minVal: 0
                    maxVal: 20000
                    step: 50
                    rawValue: col.d.fc !== undefined ? root.clamp(Number(col.d.fc), 0, 20000) : 0
                    fraction: (rawValue - minVal) / (maxVal - minVal)
                    onValueCommitted: v => root.emitParams([[root.prefix + ".fc", Math.round(v)]])
                }

                // Mode selector (0..4)
                Item {
                    width: parent.width
                    height: 24
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: root.t("drc.mode", "Режим")
                        color: root.theme.drawerDim
                        font.family: root.theme.fontUi
                        font.pixelSize: root.ts - 1.5
                    }
                    Row {
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 3
                        Repeater {
                            model: [0, 1, 2, 3, 4]
                            delegate: SegBtn {
                                required property int modelData
                                objectName: root.prefix + "ModeBtn-" + modelData
                                width: 24
                                text: String(modelData)
                                activeBtn: (col.d.mode !== undefined ? Number(col.d.mode) : 0) === modelData
                                enabledBtn: root.editable
                                onClicked: root.emitParams([[root.prefix + ".mode", modelData]])
                            }
                        }
                    }
                }

                // Crossover filter Q (2-word GroupParam: Q1, Q2 — never 3 bands!)
                ParamRow {
                    objectName: root.prefix + "Q1Row"
                    theme: root.theme
                    width: parent.width
                    label: root.t("drc.q1", "Q1 (фильтр 1)")
                    value: "Q " + root.fmtNum(col.qVals[0], 2)
                    valueFormatter: v => "Q " + root.fmtNum(v, 2)
                    interactive: root.editable
                    minVal: 0.3
                    maxVal: 8.0
                    step: 0.1
                    rawValue: col.qVals[0]
                    fraction: Math.max(0, Math.min(1, (rawValue - minVal) / (maxVal - minVal)))
                    onValueCommitted: v => {
                        const q1 = root.clamp(Math.round(v * 100) / 100, 0.3, 8.0);
                        root.emitParams([[root.prefix + ".q", [q1, col.qVals[1]]]]);
                    }
                }
                ParamRow {
                    objectName: root.prefix + "Q2Row"
                    theme: root.theme
                    width: parent.width
                    label: root.t("drc.q2", "Q2 (фильтр 2)")
                    value: "Q " + root.fmtNum(col.qVals[1], 2)
                    valueFormatter: v => "Q " + root.fmtNum(v, 2)
                    interactive: root.editable
                    minVal: 0.3
                    maxVal: 8.0
                    step: 0.1
                    rawValue: col.qVals[1]
                    fraction: Math.max(0, Math.min(1, (rawValue - minVal) / (maxVal - minVal)))
                    onValueCommitted: v => {
                        const q2 = root.clamp(Math.round(v * 100) / 100, 0.3, 8.0);
                        root.emitParams([[root.prefix + ".q", [col.qVals[0], q2]]]);
                    }
                }

                // L / M / H band selector driving 3-word GroupParams
                Item {
                    width: parent.width
                    height: 24
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: root.t("drc.band", "Полоса")
                        color: root.theme.drawerDim
                        font.family: root.theme.fontUi
                        font.pixelSize: root.ts - 1.5
                    }
                    Row {
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 4
                        Repeater {
                            model: [{ i: 0, label: "L" }, { i: 1, label: "M" }, { i: 2, label: "H" }]
                            delegate: SegBtn {
                                required property var modelData
                                objectName: (root.prefix === "drc_mon" ? "drcBandBtn-" : (root.prefix + "BandBtn-")) + modelData.label
                                width: 30
                                text: modelData.label
                                activeBtn: root.bandIndex === modelData.i
                                onClicked: root.bandIndex = modelData.i
                            }
                        }
                    }
                }

                // Threshold (3 words)
                ParamRow {
                    theme: root.theme
                    width: parent.width
                    label: root.t("drc.threshold", "Порог") + " (" + col.bTag + ")"
                    value: root.dB(col.thrVals[col.bi])
                    valueFormatter: v => root.dB(v)
                    interactive: root.editable
                    minVal: -80
                    maxVal: 0
                    step: 1
                    rawValue: col.thrVals[col.bi]
                    fraction: (rawValue - minVal) / (maxVal - minVal)
                    onValueCommitted: v => {
                        const arr = col.thrVals.slice();
                        arr[col.bi] = root.clamp(Math.round(v), -80, 0);
                        root.emitParams([[root.prefix + ".threshold", arr]]);
                    }
                }

                // Ratio (3 words)
                ParamRow {
                    theme: root.theme
                    width: parent.width
                    label: root.t("drc.ratio", "Степень сжатия") + " (" + col.bTag + ")"
                    value: Math.round(col.ratVals[col.bi]) + ":1"
                    valueFormatter: v => Math.round(v) + ":1"
                    interactive: root.editable
                    minVal: 1
                    maxVal: 100
                    step: 1
                    rawValue: col.ratVals[col.bi]
                    fraction: (rawValue - minVal) / (maxVal - minVal)
                    onValueCommitted: v => {
                        const arr = col.ratVals.slice();
                        arr[col.bi] = root.clamp(Math.round(v), 1, 100);
                        root.emitParams([[root.prefix + ".ratio", arr]]);
                    }
                }

                // Attack (3 words)
                ParamRow {
                    theme: root.theme
                    width: parent.width
                    label: root.t("drc.attack", "Атака") + " (" + col.bTag + ")"
                    value: Math.round(col.atkVals[col.bi]) + " " + root.t("eq.unit.ms", "мс")
                    valueFormatter: v => Math.round(v) + " " + root.t("eq.unit.ms", "мс")
                    interactive: root.editable
                    minVal: 1
                    maxVal: 500
                    step: 1
                    rawValue: col.atkVals[col.bi]
                    fraction: (rawValue - minVal) / (maxVal - minVal)
                    onValueCommitted: v => {
                        const arr = col.atkVals.slice();
                        arr[col.bi] = root.clamp(Math.round(v), 1, 500);
                        root.emitParams([[root.prefix + ".attack", arr]]);
                    }
                }

                // Release (3 words)
                ParamRow {
                    theme: root.theme
                    width: parent.width
                    label: root.t("drc.release", "Спад") + " (" + col.bTag + ")"
                    value: Math.round(col.relVals[col.bi]) + " " + root.t("eq.unit.ms", "мс")
                    valueFormatter: v => Math.round(v) + " " + root.t("eq.unit.ms", "мс")
                    interactive: root.editable
                    minVal: 10
                    maxVal: 2000
                    step: 10
                    rawValue: col.relVals[col.bi]
                    fraction: (rawValue - minVal) / (maxVal - minVal)
                    onValueCommitted: v => {
                        const arr = col.relVals.slice();
                        arr[col.bi] = root.clamp(Math.round(v), 10, 2000);
                        root.emitParams([[root.prefix + ".release", arr]]);
                    }
                }

                // Pregain 1 & 2 (2-word GroupParam; null / raw 0 renders as "−∞")
                ParamRow {
                    objectName: root.prefix + "Pregain1Row"
                    theme: root.theme
                    width: parent.width
                    label: root.t("drc.pregain1", "Подъём 1")
                    value: root.pregainDisplay(col.d, 0)
                    valueFormatter: v => root.dB(v)
                    interactive: root.editable
                    minVal: -20
                    maxVal: 6
                    step: 0.5
                    dblClickValue: 0
                    rawValue: root.pregainSliderVal(col.d, 0)
                    fraction: Math.max(0, Math.min(1, (rawValue - minVal) / (maxVal - minVal)))
                    centre: 20 / 26
                    onValueCommitted: v => {
                        const p1 = root.clamp(Math.round(v * 2) / 2, -20, 6);
                        const p2 = root.pregainWriteElem(col.d, 1);
                        root.emitParams([[root.prefix + ".pregain", [p1, p2]]]);
                    }
                }
                ParamRow {
                    objectName: root.prefix + "Pregain2Row"
                    theme: root.theme
                    width: parent.width
                    label: root.t("drc.pregain2", "Подъём 2")
                    value: root.pregainDisplay(col.d, 1)
                    valueFormatter: v => root.dB(v)
                    interactive: root.editable
                    minVal: -20
                    maxVal: 6
                    step: 0.5
                    dblClickValue: 0
                    rawValue: root.pregainSliderVal(col.d, 1)
                    fraction: Math.max(0, Math.min(1, (rawValue - minVal) / (maxVal - minVal)))
                    centre: 20 / 26
                    onValueCommitted: v => {
                        const p1 = root.pregainWriteElem(col.d, 0);
                        const p2 = root.clamp(Math.round(v * 2) / 2, -20, 6);
                        root.emitParams([[root.prefix + ".pregain", [p1, p2]]]);
                    }
                }
            }
        }

        Text {
            id: noteLbl
            visible: root.noteText !== ""
            anchors.bottom: parent.bottom
            width: parent.width
            wrapMode: Text.WordWrap
            text: root.noteText
            color: root.theme.drawerFaint
            font.family: root.theme.fontUi
            font.pixelSize: root.ts - 2.2
            lineHeight: 1.12
        }
    }
}
