import QtQuick

// Reusable 10-band EQ editor card for eq (0xA2), mon_eq (0xA5), rec_eq (0xA6),
// music_eq1 (0xA0), and music_eq2 (0xA1). Each instance owns its own selectedSlot,
// type picker, and draft hold timer so state never leaks across tabs or cards.
Card {
    id: root
    required property QtObject sc3
    required property string prefix          // "eq" | "mon_eq" | "rec_eq" | "music_eq1" | "music_eq2"
    property var eqData: null
    property bool editable: false
    property string tierRequired: "dsp_safe"
    property var rtaBins: []
    property string noteText: ""
    property string pendingNoteText: ""
    property string graphObjectName: ""
    property string pregainObjectName: ""
    property bool useExternalCommit: false
    property bool manualBatch: false
    signal paramsRequested(var changes)

    property int selectedSlot: -1
    property bool typePickerOpen: false
    property var draftBands: null
    property bool draggingBand: false
    property string lastDataSig: ""
    property string commitBaseSig: ""

    onSelectedSlotChanged: root.typePickerOpen = false

    function t(k, fallback) {
        void(root.sc3.lang);
        const s = root.sc3 && root.sc3.tr ? root.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }
    readonly property bool isEn: root.sc3 && root.sc3.lang === "en"
    readonly property real ts: root.theme.uiTextSize

    readonly property var kindToWrite: ({
        "pk": "peak", "ls": "lowshelf", "hs": "highshelf",
        "lp": "lowpass", "hp": "highpass", "bp": "bandpass", "notch": "notch"
    })
    readonly property var eqTypeItems: [
        { kind: "pk", write: "peak", fallbackRu: "пик", fallbackEn: "peak" },
        { kind: "ls", write: "lowshelf", fallbackRu: "полка НЧ", fallbackEn: "low shelf" },
        { kind: "hs", write: "highshelf", fallbackRu: "полка ВЧ", fallbackEn: "high shelf" },
        { kind: "lp", write: "lowpass", fallbackRu: "ФНЧ", fallbackEn: "low-pass" },
        { kind: "hp", write: "highpass", fallbackRu: "ФВЧ", fallbackEn: "high-pass" },
        { kind: "bp", write: "bandpass", fallbackRu: "полоса", fallbackEn: "band-pass" },
        { kind: "notch", write: "notch", fallbackRu: "режекция", fallbackEn: "notch" }
    ]

    function typeLabel(kindOrWrite) {
        const w = kindToWrite[kindOrWrite] || kindOrWrite || "peak";
        for (let i = 0; i < eqTypeItems.length; ++i) {
            const it = eqTypeItems[i];
            if (it.write === w)
                return t("eq.type." + w, isEn ? it.fallbackEn : it.fallbackRu);
        }
        return w;
    }
    function isShaped(kind) {
        return kind === "pk" || kind === "ls" || kind === "hs";
    }
    function fmtNum(v, digits) {
        const s = Number(v || 0).toFixed(digits);
        return isEn ? s : s.replace(".", ",");
    }
    function dB(v) {
        const num = Number(v || 0);
        const sign = num > 0.05 ? "+" : num < -0.05 ? "−" : "";
        return sign + fmtNum(Math.abs(num), 1) + " " + t("eq.unit.db", isEn ? "dB" : "дБ");
    }
    function fmtDbShort(v) {
        const num = Number(v || 0);
        const sign = num > 0.05 ? "+" : num < -0.05 ? "−" : "";
        return sign + fmtNum(Math.abs(num), 1);
    }
    function fmtHz(f) {
        const n = Math.round(Number(f || 0));
        return n >= 1000
            ? fmtNum(n / 1000, n % 1000 ? 1 : 0) + " " + t("eq.unit.khz", isEn ? "kHz" : "кГц")
            : n + " " + t("eq.unit.hz", isEn ? "Hz" : "Гц");
    }
    function slotObj(n) {
        if (!eqData || !eqData.slots || n < 1 || n > eqData.slots.length) return null;
        return eqData.slots[n - 1];
    }
    function dataSignature(obj) {
        if (!obj || !obj.slots) return "";
        const parts = [obj.on === false ? "0" : "1", String(obj.pregainDb || 0)];
        for (let i = 0; i < obj.slots.length; ++i) {
            const s = obj.slots[i];
            if (!s) continue;
            parts.push((s.on ? "1" : "0") + ":" + (s.kind || "") + ":" + Math.round(s.f || 0)
                       + ":" + Number(s.q || 0).toFixed(2) + ":" + Number(s.g || 0).toFixed(1));
        }
        return parts.join("|");
    }
    function enabledSlotBands(obj) {
        if (!obj) return [];
        if (obj.bands && obj.bands.length > 0) return obj.bands;
        const out = [];
        const sl = obj.slots || [];
        for (let i = 0; i < sl.length; ++i) {
            const s = sl[i];
            if (s && s.on && !s.empty)
                out.push({ n: s.n, kind: s.kind, f: s.f, q: s.q, g: s.g, name: s.name });
        }
        return out;
    }
    function updateDraft(bands, slotN, freq, gain, q) {
        const base = (bands || []).slice();
        const out = [];
        for (let i = 0; i < base.length; ++i) {
            const b = base[i];
            if (b && b.n === slotN)
                out.push(Object.assign({}, b, { f: freq, g: gain, q: q }));
            else
                out.push(b);
        }
        return out;
    }
    function clearDraft() {
        draftHoldTimer.stop();
        root.draggingBand = false;
        root.draftBands = null;
        root.commitBaseSig = "";
    }
    function emitParams(changes) {
        if (!changes || changes.length === 0) return;
        if (root.useExternalCommit)
            root.paramsRequested(changes);
        else if (root.sc3 && root.sc3.patchParams)
            root.sc3.patchParams(changes);
    }
    function addBandAt(freq, gain) {
        if (!eqData || !eqData.slots) return;
        let emptySlot = null;
        for (let i = 0; i < eqData.slots.length; ++i) {
            const s = eqData.slots[i];
            if (s && s.empty) { emptySlot = s; break; }
        }
        if (!emptySlot) return;
        const n = emptySlot.n;
        root.selectedSlot = n;
        root.emitParams([
            [root.prefix + "." + n + ".type", "peak"],
            [root.prefix + "." + n + ".freq", Math.max(20, Math.min(20000, Math.round(freq)))],
            [root.prefix + "." + n + ".q", 1.0],
            [root.prefix + "." + n + ".gain", Math.max(-15, Math.min(15, Math.round(gain * 10) / 10))],
            [root.prefix + "." + n + ".on", "on"]
        ]);
    }
    function toggleBand(slot) {
        if (!slot) return;
        if (slot.on) {
            root.emitParams([[root.prefix + "." + slot.n + ".on", "off"]]);
        } else if (slot.empty) {
            const wt = kindToWrite[slot.kind] || "peak";
            root.emitParams([
                [root.prefix + "." + slot.n + ".type", wt],
                [root.prefix + "." + slot.n + ".freq", 1000],
                [root.prefix + "." + slot.n + ".q", 0.7],
                [root.prefix + "." + slot.n + ".gain", 0],
                [root.prefix + "." + slot.n + ".on", "on"]
            ]);
        } else {
            root.emitParams([[root.prefix + "." + slot.n + ".on", "on"]]);
        }
    }
    function selectBandType(slot, writeType) {
        root.typePickerOpen = false;
        if (!slot) return;
        const changes = [[root.prefix + "." + slot.n + ".type", writeType]];
        if (slot.empty) {
            changes.push([root.prefix + "." + slot.n + ".freq", 1000]);
            changes.push([root.prefix + "." + slot.n + ".q", 0.7]);
        }
        root.emitParams(changes);
    }

    Timer {
        id: draftHoldTimer
        interval: 1500
        repeat: false
        onTriggered: {
            if (!root.draggingBand && !root.manualBatch) {
                root.draftBands = null;
                root.commitBaseSig = "";
            }
        }
    }

    onEqDataChanged: {
        const sig = dataSignature(root.eqData);
        if (sig !== root.lastDataSig) {
            root.lastDataSig = sig;
            if (!root.draggingBand && !root.manualBatch && root.draftBands !== null && sig !== root.commitBaseSig) {
                draftHoldTimer.stop();
                root.draftBands = null;
                root.commitBaseSig = "";
            }
        }
    }

    ready: root.eqData !== null && root.eqData.slots !== undefined
    badge: ready && root.eqData.on === false ? root.t("eq.off", "выкл") : root.t("eq.on", "вкл")
    badgeOn: root.eqData ? root.eqData.on !== false : false
    badgeInteractive: root.editable && ready
    pendingText: root.t("common.later", "Загрузка…")
    pendingNote: root.pendingNoteText
    onBadgeClicked: {
        if (!root.editable || !root.eqData) return;
        root.emitParams([[root.prefix + ".on", root.eqData.on === false ? "on" : "off"]]);
    }

    component EqBtn: Rectangle {
        property string text: ""
        property bool enabledBtn: true
        property bool activeBtn: false
        property bool danger: false
        signal clicked()
        implicitWidth: eqBtnTxt.implicitWidth + 12
        implicitHeight: 22
        radius: root.theme.uiRadius === 0 ? 0 : 4
        opacity: enabledBtn ? 1 : 0.4
        color: activeBtn ? Qt.alpha(root.theme.accent, 0.2)
             : danger && eqBtnArea.containsMouse && enabledBtn ? Qt.alpha(root.theme.warn, 0.2)
             : eqBtnArea.containsMouse && enabledBtn ? root.theme.menuHover : root.theme.graphBg
        border.width: 1
        border.color: activeBtn ? root.theme.accent
                    : danger ? Qt.alpha(root.theme.warn, 0.65)
                    : root.theme.drawerCardEdge
        Text {
            id: eqBtnTxt
            anchors.centerIn: parent
            width: Math.max(0, parent.width - 4)
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideRight
            text: parent.text
            color: parent.activeBtn ? root.theme.accent
                 : parent.danger ? root.theme.warn : root.theme.drawerText
            font.family: root.theme.fontUi
            font.pixelSize: root.ts - 2
            font.bold: parent.activeBtn
        }
        MouseArea {
            id: eqBtnArea
            anchors.fill: parent
            enabled: parent.enabledBtn
            hoverEnabled: true
            cursorShape: parent.enabledBtn ? Qt.PointingHandCursor : Qt.ArrowCursor
            onClicked: parent.clicked()
        }
    }

    Item {
        id: editorBody
        readonly property real noteReserve: root.noteText !== "" ? 18 : 0
        readonly property real gridH: 82
        readonly property real boxH: 60
        readonly property real pregainH: 31
        readonly property real graphH: Math.max(82, height - gridH - boxH - pregainH - noteReserve - 16)

        EqGraph {
            id: eqGraph
            objectName: root.graphObjectName !== "" ? root.graphObjectName : (root.prefix + "Graph")
            theme: root.theme
            width: parent.width
            height: editorBody.graphH
            eqEnabled: root.eqData.on !== false
            bands: root.draftBands !== null ? root.draftBands : root.enabledSlotBands(root.eqData)
            selected: root.selectedSlot < 0 ? (root.eqData.selected ?? -1) : -1
            selectedSlot: root.selectedSlot
            editable: root.editable
            spectrum: root.rtaBins
            unitHz: root.t("eq.unit.hz", root.isEn ? "Hz" : "Гц")
            unitKhz: root.t("eq.unit.khz", root.isEn ? "kHz" : "кГц")
            unitDb: root.t("eq.unit.db", root.isEn ? "dB" : "дБ")
            useComma: !root.isEn
            onBandSelected: slotN => root.selectedSlot = slotN
            onBandEdited: (slotN, freq, gain, q) => {
                draftHoldTimer.stop();
                root.draggingBand = true;
                const base = root.draftBands !== null ? root.draftBands : root.enabledSlotBands(root.eqData);
                root.draftBands = root.updateDraft(base, slotN, freq, gain, q);
            }
            onBandCommitted: (slotN, freq, gain, q) => {
                root.draggingBand = false;
                root.commitBaseSig = root.dataSignature(root.eqData);
                const slot = root.slotObj(slotN);
                const ch = [
                    [root.prefix + "." + slotN + ".freq", Math.max(20, Math.min(20000, Math.round(freq)))],
                    [root.prefix + "." + slotN + ".q", Math.max(0.3, Math.min(8.0, Math.round(q * 100) / 100))]
                ];
                if (slot && root.isShaped(slot.kind))
                    ch.push([root.prefix + "." + slotN + ".gain", Math.max(-15, Math.min(15, Math.round(gain * 10) / 10))]);
                root.emitParams(ch);
                if (!root.manualBatch)
                    draftHoldTimer.restart();
            }
            onBandToggled: slotN => {
                const slot = root.slotObj(slotN);
                if (!slot) return;
                root.toggleBand(slot);
            }
            onSlotAdded: (freq, gain) => root.addBandAt(freq, gain)
        }

        // 10-slot chip grid (5x2) with strict clipping and elision so labels never overflow
        Grid {
            id: slotGrid
            y: eqGraph.height + 5
            width: parent.width
            columns: 5
            columnSpacing: 5
            rowSpacing: 4
            readonly property real cw: (width - 4 * columnSpacing) / 5
            Repeater {
                model: root.eqData.slots
                delegate: Rectangle {
                    id: chip
                    required property var modelData
                    readonly property var slot: modelData
                    readonly property bool sel: root.selectedSlot === slot.n
                    objectName: root.prefix + "SlotChip-" + slot.n
                    width: slotGrid.cw
                    height: 39
                    radius: root.theme.uiRadius === 0 ? 0 : 5
                    color: sel ? Qt.alpha(root.theme.accent, 0.16)
                         : slot.on ? Qt.alpha(root.theme.accent, 0.08) : "transparent"
                    border.width: sel ? 1.5 : 1
                    border.color: sel ? root.theme.accent
                                : slot.on ? Qt.alpha(root.theme.accent, 0.55) : root.theme.drawerCardEdge
                    opacity: slot.on || sel ? 1 : slot.empty ? 0.45 : 0.65
                    clip: true
                    Column {
                        x: 7
                        width: Math.max(0, chip.width - 14)
                        anchors.verticalCenter: parent.verticalCenter
                        clip: true
                        spacing: 0
                        Text {
                            width: parent.width
                            elide: Text.ElideRight
                            text: chip.slot.n + " " + (chip.slot.empty ? "—" : root.fmtHz(chip.slot.f))
                            color: chip.slot.on || chip.sel ? root.theme.accent : root.theme.drawerText
                            font.family: root.theme.fontValue
                            font.pixelSize: root.ts - 1.8
                            font.bold: true
                        }
                        Text {
                            width: parent.width
                            elide: Text.ElideRight
                            text: chip.slot.empty
                                  ? root.t("eq.empty", "пусто")
                                  : root.typeLabel(chip.slot.kind) + (chip.slot.on ? "" : " · " + root.t("eq.off", "выкл"))
                            color: root.theme.drawerDim
                            font.family: root.theme.fontUi
                            font.pixelSize: root.ts - 2.6
                        }
                        Text {
                            visible: !chip.slot.empty
                            width: parent.width
                            elide: Text.ElideRight
                            text: (chip.slot.shaped ? root.fmtDbShort(chip.slot.g) + " · " : "")
                                  + "Q" + root.fmtNum(chip.slot.q, 2)
                            color: root.theme.drawerFaint
                            font.family: root.theme.fontValue
                            font.pixelSize: root.ts - 2.8
                        }
                    }
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.selectedSlot = chip.slot.n
                    }
                }
            }
        }

        // Inline 2-row band editor (adapts cleanly from 330 px to 600+ px widths)
        Rectangle {
            id: editorBox
            y: slotGrid.y + editorBody.gridH + 5
            width: parent.width
            height: editorBody.boxH
            radius: root.theme.uiRadius === 0 ? 0 : 5
            color: root.theme.graphBg
            border.width: 1
            border.color: root.selectedSlot > 0 ? Qt.alpha(root.theme.accent, 0.4) : root.theme.drawerCardEdge

            readonly property var selSlot: root.slotObj(root.selectedSlot)

            Text {
                visible: !editorBox.selSlot
                anchors.centerIn: parent
                width: parent.width - 14
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                text: root.editable
                      ? root.t("eq.slot_hint", "Выберите слот для правки или дважды щёлкните по графику")
                      : root.t("eq.enable_write_hint", "Включите запись в настройках для правки EQ")
                color: root.theme.drawerFaint
                font.family: root.theme.fontUi
                font.pixelSize: root.ts - 2
            }

            // Row 1: enable/disable, 7-type selector button, clear
            Item {
                visible: !!editorBox.selSlot
                x: 6
                y: 5
                width: parent.width - 12
                height: 23

                Row {
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 5
                    EqBtn {
                        objectName: root.prefix + "BandToggleBtn"
                        enabledBtn: root.editable && !!editorBox.selSlot
                        activeBtn: !!editorBox.selSlot && editorBox.selSlot.on
                        implicitWidth: 58
                        text: editorBox.selSlot
                              ? (editorBox.selSlot.n + ":" + (editorBox.selSlot.on ? root.t("eq.on", "вкл") : root.t("eq.off", "выкл")))
                              : ""
                        onClicked: root.toggleBand(editorBox.selSlot)
                    }
                    EqBtn {
                        objectName: root.prefix + "BandTypeBtn"
                        enabledBtn: root.editable && !!editorBox.selSlot
                        activeBtn: root.typePickerOpen
                        implicitWidth: Math.min(128, Math.max(82, editorBox.width - 134))
                        text: editorBox.selSlot ? (root.typeLabel(editorBox.selSlot.kind) + " ▾") : ""
                        onClicked: root.typePickerOpen = !root.typePickerOpen
                    }
                }
                EqBtn {
                    objectName: root.prefix + "BandClearBtn"
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    enabledBtn: root.editable && !!editorBox.selSlot && (!editorBox.selSlot.empty || editorBox.selSlot.on)
                    danger: true
                    implicitWidth: 48
                    text: root.t("eq.clear_short", root.isEn ? "Clr" : "Сбр.")
                    Accessible.name: root.t("eq.clear", "Очистить")
                    onClicked: {
                        const n = editorBox.selSlot.n;
                        root.typePickerOpen = false;
                        root.emitParams([
                            [root.prefix + "." + n + ".on", "off"],
                            [root.prefix + "." + n + ".freq", 0],
                            [root.prefix + "." + n + ".q", 0],
                            [root.prefix + "." + n + ".gain", 0]
                        ]);
                    }
                }
            }

            // Row 2: proportional Freq / Q / Gain steppers
            Row {
                id: stepRow
                visible: !!editorBox.selSlot
                x: 6
                y: 32
                width: parent.width - 12
                height: 23
                spacing: 6
                readonly property real cellW: (width - 2 * spacing) / 3
                readonly property var sl: editorBox.selSlot
                readonly property bool canEditSlot: root.editable && !!sl && !sl.empty

                // Freq stepper
                Item {
                    width: stepRow.cellW
                    height: 22
                    EqBtn {
                        anchors.left: parent.left
                        enabledBtn: stepRow.canEditSlot
                        implicitWidth: 20
                        text: "−"
                        onClicked: {
                            const nf = Math.max(20, Math.round(stepRow.sl.f * 0.85));
                            root.emitParams([[root.prefix + "." + stepRow.sl.n + ".freq", nf]]);
                        }
                    }
                    Text {
                        x: 21
                        width: Math.max(0, parent.width - 42)
                        anchors.verticalCenter: parent.verticalCenter
                        horizontalAlignment: Text.AlignHCenter
                        elide: Text.ElideRight
                        text: stepRow.sl && !stepRow.sl.empty ? root.fmtHz(stepRow.sl.f) : "—"
                        color: stepRow.canEditSlot ? root.theme.drawerText : root.theme.drawerFaint
                        font.family: root.theme.fontValue
                        font.pixelSize: root.ts - 2.3
                        font.features: { "tnum": 1 }
                    }
                    EqBtn {
                        anchors.right: parent.right
                        enabledBtn: stepRow.canEditSlot
                        implicitWidth: 20
                        text: "+"
                        onClicked: {
                            const nf = Math.min(20000, Math.round(stepRow.sl.f * 1.18));
                            root.emitParams([[root.prefix + "." + stepRow.sl.n + ".freq", nf]]);
                        }
                    }
                }

                // Q stepper
                Item {
                    width: stepRow.cellW
                    height: 22
                    EqBtn {
                        anchors.left: parent.left
                        enabledBtn: stepRow.canEditSlot
                        implicitWidth: 20
                        text: "−"
                        onClicked: {
                            const nq = Math.max(0.3, Math.round((Number(stepRow.sl.q || 0.7) - 0.2) * 100) / 100);
                            root.emitParams([[root.prefix + "." + stepRow.sl.n + ".q", nq]]);
                        }
                    }
                    Text {
                        x: 21
                        width: Math.max(0, parent.width - 42)
                        anchors.verticalCenter: parent.verticalCenter
                        horizontalAlignment: Text.AlignHCenter
                        elide: Text.ElideRight
                        text: stepRow.sl && !stepRow.sl.empty ? ("Q" + root.fmtNum(stepRow.sl.q || 0, 2)) : "Q—"
                        color: stepRow.canEditSlot ? root.theme.drawerText : root.theme.drawerFaint
                        font.family: root.theme.fontValue
                        font.pixelSize: root.ts - 2.3
                        font.features: { "tnum": 1 }
                    }
                    EqBtn {
                        anchors.right: parent.right
                        enabledBtn: stepRow.canEditSlot
                        implicitWidth: 20
                        text: "+"
                        onClicked: {
                            const nq = Math.min(8.0, Math.round((Number(stepRow.sl.q || 0.7) + 0.2) * 100) / 100);
                            root.emitParams([[root.prefix + "." + stepRow.sl.n + ".q", nq]]);
                        }
                    }
                }

                // Gain stepper
                Item {
                    readonly property bool canGain: stepRow.canEditSlot && root.isShaped(stepRow.sl.kind)
                    width: stepRow.cellW
                    height: 22
                    EqBtn {
                        anchors.left: parent.left
                        enabledBtn: parent.canGain
                        implicitWidth: 20
                        text: "−"
                        onClicked: {
                            const ng = Math.max(-15, Math.round((Number(stepRow.sl.g || 0) - 0.5) * 10) / 10);
                            root.emitParams([[root.prefix + "." + stepRow.sl.n + ".gain", ng]]);
                        }
                    }
                    Text {
                        x: 21
                        width: Math.max(0, parent.width - 42)
                        anchors.verticalCenter: parent.verticalCenter
                        horizontalAlignment: Text.AlignHCenter
                        elide: Text.ElideRight
                        text: parent.canGain || (stepRow.sl && !stepRow.sl.empty && root.isShaped(stepRow.sl.kind))
                              ? root.fmtDbShort(stepRow.sl.g) : "—"
                        color: parent.canGain ? root.theme.drawerText : root.theme.drawerFaint
                        font.family: root.theme.fontValue
                        font.pixelSize: root.ts - 2.3
                        font.features: { "tnum": 1 }
                    }
                    EqBtn {
                        anchors.right: parent.right
                        enabledBtn: parent.canGain
                        implicitWidth: 20
                        text: "+"
                        onClicked: {
                            const ng = Math.min(15, Math.round((Number(stepRow.sl.g || 0) + 0.5) * 10) / 10);
                            root.emitParams([[root.prefix + "." + stepRow.sl.n + ".gain", ng]]);
                        }
                    }
                }
            }
        }

        // Inline 7-type selector popover rendered above editorBox so it never clips
        Rectangle {
            id: typePopover
            objectName: root.prefix + "TypePopover"
            visible: root.typePickerOpen && !!editorBox.selSlot
            z: 20
            x: 0
            y: editorBox.y - height - 4
            width: parent.width
            height: typeGrid.implicitHeight + 12
            radius: root.theme.uiRadius === 0 ? 0 : 6
            color: root.theme.menuBg
            border.width: 1
            border.color: Qt.alpha(root.theme.accent, 0.7)

            Grid {
                id: typeGrid
                x: 6
                y: 6
                width: parent.width - 12
                columns: 4
                columnSpacing: 4
                rowSpacing: 4
                readonly property real tw: (width - 3 * columnSpacing) / 4
                Repeater {
                    model: root.eqTypeItems
                    delegate: EqBtn {
                        required property var modelData
                        objectName: root.prefix + "TypeOption-" + modelData.write
                        width: typeGrid.tw
                        implicitHeight: 24
                        enabledBtn: root.editable && !!editorBox.selSlot
                        activeBtn: !!editorBox.selSlot && (root.kindToWrite[editorBox.selSlot.kind] || "peak") === modelData.write
                        text: root.t("eq.type." + modelData.write, root.isEn ? modelData.fallbackEn : modelData.fallbackRu)
                        onClicked: root.selectBandType(editorBox.selSlot, modelData.write)
                    }
                }
            }
        }

        // Master EQ pregain (-12..+6 dB, double-click -> 0 dB)
        ParamRow {
            objectName: root.pregainObjectName !== "" ? root.pregainObjectName : (root.prefix + "PregainRow")
            y: editorBox.y + editorBody.boxH + 4
            theme: root.theme
            width: parent.width
            label: root.t("eq.pregain", "Предусиление")
            value: root.dB(root.eqData.pregainDb !== undefined ? root.eqData.pregainDb : 0)
            valueFormatter: v => root.dB(v)
            interactive: root.editable
            minVal: -12
            maxVal: 6
            step: 0.5
            dblClickValue: 0
            rawValue: root.eqData.pregainDb !== undefined ? Number(root.eqData.pregainDb) : 0
            fraction: Math.max(0, Math.min(1, (rawValue + 12) / 18))
            centre: 12 / 18
            onValueCommitted: v => root.emitParams([[root.prefix + ".pregain", Math.round(v * 2) / 2]])
        }

        Text {
            visible: root.noteText !== ""
            y: editorBox.y + editorBody.boxH + editorBody.pregainH + 6
            width: parent.width
            elide: Text.ElideRight
            text: root.noteText
            color: root.theme.drawerFaint
            font.family: root.theme.fontUi
            font.pixelSize: root.ts - 2.2
        }
    }
}
