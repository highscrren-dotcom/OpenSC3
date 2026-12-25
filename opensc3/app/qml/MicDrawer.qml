import QtQuick

// MIC drawer: three sub-tabs:
//   "pc"  — voice EQ (0xA2), gate (0x82), compressor note, MIC trim (0xAC);
//   "mon" — monitor EQ (0xA5), monitor DRC (0x9E), post/rec EQ (0xA6) — headphones only;
//   "hw"  — strictly read-only PGA1 (0x06), ADC1 (0x07), AGC1 (0x08) diagnostics.
Drawer {
    id: drawer
    required property QtObject sc3
    property string activeTab: "pc"    // "pc" | "mon" | "hw"
    property int selectedSlot: -1      // 1..10 in active EQ
    property int drcBand: 0            // 0 = L, 1 = M, 2 = H in DRC monitor card
    property var eqDraftBands: null    // local 60 FPS preview while dragging EqGraph
    property var monEqDraftBands: null
    property var recEqDraftBands: null
    property var pendingChanges: ({})  // staged changes when apply_mode === "manual_batch"

    Component.onDestruction: {
        if (drawer.sc3 && drawer.sc3.rtaEnabled && drawer.sc3.setRtaEnabled)
            drawer.sc3.setRtaEnabled(false);
        if (drawer.sc3 && drawer.sc3.voiceCheckState !== "idle" && drawer.sc3.stopVoiceCheck)
            drawer.sc3.stopVoiceCheck();
    }

    function t(k, fallback) {
        void(drawer.sc3.lang);
        const s = drawer.sc3 && drawer.sc3.tr ? drawer.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }

    readonly property var dsp: sc3.dsp || ({})
    readonly property var eqData: dsp.eq && dsp.eq.slots ? dsp.eq : null
    readonly property var gateData: dsp.gate && dsp.gate.rows ? dsp.gate : null
    readonly property var compData: dsp.comp && dsp.comp.reduction ? dsp.comp : null
    readonly property var gainData: dsp.gain && dsp.gain.value !== undefined ? dsp.gain : null
    readonly property var monEqData: dsp.monEq && dsp.monEq.slots ? dsp.monEq : null
    readonly property var recEqData: dsp.recEq && dsp.recEq.slots ? dsp.recEq : null
    readonly property var drcMonData: dsp.drcMon && dsp.drcMon.rows ? dsp.drcMon : null
    readonly property var hwData: dsp.hwInput || null

    readonly property bool isManualBatch: {
        const cfg = sc3.config;
        return !!(cfg && cfg.safety && cfg.safety.apply_mode === "manual_batch");
    }
    readonly property bool canWriteSafe: sc3.connected && !sc3.frozen && sc3.writeTier !== "off"
    readonly property bool canWriteFull: sc3.connected && !sc3.frozen && sc3.writeTier === "dsp_full"
    readonly property int pendingCount: Object.keys(pendingChanges).length

    readonly property var kindToWrite: ({
        "pk": "peak", "ls": "lowshelf", "hs": "highshelf",
        "lp": "lowpass", "hp": "highpass", "bp": "bandpass", "notch": "notch"
    })
    readonly property var kindOrder: ["peak", "lowshelf", "highshelf", "lowpass", "highpass", "bandpass", "notch"]
    readonly property var kindShortNames: ({
        "peak": "пик", "lowshelf": "полка НЧ", "highshelf": "полка ВЧ",
        "lowpass": "ФНЧ", "highpass": "ФВЧ", "bandpass": "полоса", "notch": "режекция"
    })

    title: t("mic.title", "MIC")
    subtitle: t("mic.subtitle", "Обработка голоса")
    collapseText: t("common.collapse", "Свернуть")
    note: !sc3.connected ? t("link.disconnected", "отключён")
        : sc3.frozen ? t("header.frozen", "Запись в SC3 заблокирована")
        : sc3.writeTier === "off" ? t("profile.write_off_hint", "Запись в SC3 выключена — включите в настройках")
        : t("mic.note", "Изменения применяются вне эфира со сверкой чтением назад")
    bodyHeight: 376

    onActiveTabChanged: {
        if (activeTab === "mon" && (!monEqData || !drcMonData || !recEqData)) {
            if (sc3 && sc3.requestSectionNodes) sc3.requestSectionNodes("mic");
        } else if (activeTab === "hw" && !hwData) {
            if (sc3 && sc3.requestSectionNodes) sc3.requestSectionNodes("mic");
        }
    }

    function dB(v) {
        const num = Number(v || 0);
        const s = Math.abs(num).toFixed(1).replace(".", ",");
        return (num > 0.05 ? "+" : num < -0.05 ? "−" : "") + s + " " + t("eq.unit.db", "дБ");
    }
    function fmtHz(f) {
        const n = Math.round(Number(f || 0));
        return n >= 1000 ? (n / 1000).toFixed(n % 1000 ? 1 : 0).replace(".", ",") + " " + t("eq.unit.khz", "кГц")
                         : n + " " + t("eq.unit.hz", "Гц");
    }
    function isShaped(kind) {
        return kind === "pk" || kind === "ls" || kind === "hs";
    }
    function slotObj(eqObj, n) {
        if (!eqObj || !eqObj.slots || n < 1 || n > eqObj.slots.length) return null;
        return eqObj.slots[n - 1];
    }
    function commitParams(changes) {
        if (!changes || changes.length === 0) return;
        if (isManualBatch) {
            const copy = Object.assign({}, pendingChanges);
            for (const pair of changes) copy[pair[0]] = pair[1];
            pendingChanges = copy;
        } else if (sc3 && sc3.patchParams) {
            sc3.patchParams(changes);
        }
    }
    function flushPending() {
        const keys = Object.keys(pendingChanges);
        if (keys.length === 0) return;
        const list = [];
        for (const k of keys) list.push([k, pendingChanges[k]]);
        pendingChanges = ({});
        eqDraftBands = null;
        monEqDraftBands = null;
        recEqDraftBands = null;
        if (sc3 && sc3.patchParams) sc3.patchParams(list);
    }
    function resetPending() {
        pendingChanges = ({});
        eqDraftBands = null;
        monEqDraftBands = null;
        recEqDraftBands = null;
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
    function addBandAt(eqObj, prefix, freq, gain) {
        if (!eqObj || !eqObj.slots) return;
        let emptySlot = null;
        for (const s of eqObj.slots) {
            if (s.empty) { emptySlot = s; break; }
        }
        if (!emptySlot) return;
        const n = emptySlot.n;
        selectedSlot = n;
        commitParams([
            [prefix + "." + n + ".type", "peak"],
            [prefix + "." + n + ".freq", Math.round(freq)],
            [prefix + "." + n + ".q", 1.0],
            [prefix + "." + n + ".gain", Math.round(gain * 10) / 10],
            [prefix + "." + n + ".on", "on"]
        ]);
    }
    function cycleType(prefix, slot) {
        if (!slot) return;
        const cur = kindToWrite[slot.kind] || "peak";
        const idx = kindOrder.indexOf(cur);
        const next = kindOrder[(idx + 1) % kindOrder.length];
        const f = slot.empty ? 1000 : Math.max(20, Math.round(slot.f));
        const q = slot.empty ? 0.7 : Math.max(0.3, Math.min(8.0, Number(slot.q || 0.7)));
        const changes = [[prefix + "." + slot.n + ".type", next]];
        if (slot.empty) {
            changes.push([prefix + "." + slot.n + ".freq", f]);
            changes.push([prefix + "." + slot.n + ".q", q]);
        }
        commitParams(changes);
    }

    component SmallBtn: Rectangle {
        property string text: ""
        property bool enabledBtn: true
        property bool activeBtn: false
        property bool danger: false
        signal clicked()
        implicitWidth: btnTxt.implicitWidth + 14
        implicitHeight: 24
        radius: drawer.theme.uiRadius === 0 ? 0 : 4
        opacity: enabledBtn ? 1 : 0.4
        color: activeBtn ? Qt.alpha(drawer.theme.accent, 0.2)
             : danger && btnArea.containsMouse ? Qt.alpha(drawer.theme.warn, 0.2)
             : btnArea.containsMouse && enabledBtn ? drawer.theme.menuHover : drawer.theme.graphBg
        border.width: 1
        border.color: activeBtn ? drawer.theme.accent
                    : danger ? Qt.alpha(drawer.theme.warn, 0.65)
                    : drawer.theme.drawerCardEdge
        Text {
            id: btnTxt
            anchors.centerIn: parent
            text: parent.text
            color: parent.activeBtn ? drawer.theme.accent
                 : parent.danger ? drawer.theme.warn : drawer.theme.drawerText
            font.family: drawer.theme.fontUi
            font.pixelSize: drawer.ts - 1.5
            font.bold: parent.activeBtn
        }
        MouseArea {
            id: btnArea
            anchors.fill: parent
            enabled: parent.enabledBtn
            hoverEnabled: true
            cursorShape: parent.enabledBtn ? Qt.PointingHandCursor : Qt.ArrowCursor
            onClicked: parent.clicked()
        }
    }

    // ---- top sub-tab bar + manual batch actions
    Item {
        width: drawer.innerWidth
        height: 28

        Row {
            spacing: 6
            Repeater {
                model: [
                    { id: "pc", label: drawer.t("mic.tab.pc", "Обработка (ПК)") },
                    { id: "mon", label: drawer.t("mic.tab.monitor", "Монитор") },
                    { id: "hw", label: drawer.t("mic.tab.hw_input", "Вход (железо)") }
                ]
                delegate: Rectangle {
                    required property var modelData
                    readonly property bool sel: drawer.activeTab === modelData.id
                    objectName: "micTab-" + modelData.id
                    width: tabTxt.implicitWidth + 24
                    height: 26
                    radius: drawer.theme.uiRadius === 0 ? 0 : 5
                    color: sel ? Qt.alpha(drawer.theme.accent, 0.16)
                         : tabArea.containsMouse ? drawer.theme.menuHover : drawer.theme.graphBg
                    border.width: 1
                    border.color: sel ? drawer.theme.accent : drawer.theme.drawerCardEdge
                    Text {
                        id: tabTxt
                        anchors.centerIn: parent
                        text: parent.modelData.label
                        color: parent.sel ? drawer.theme.accent : drawer.theme.drawerText
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - 0.5
                        font.bold: parent.sel
                    }
                    MouseArea {
                        id: tabArea
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: drawer.activeTab = parent.modelData.id
                    }
                }
            }
        }

        Row {
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            spacing: 8
            Rectangle {
                visible: drawer.activeTab === "mon"
                height: 22
                width: monBadge.implicitWidth + 16
                radius: 11
                color: Qt.alpha(drawer.theme.accent, 0.14)
                border.width: 1
                border.color: Qt.alpha(drawer.theme.accent, 0.55)
                Text {
                    id: monBadge
                    anchors.centerIn: parent
                    text: drawer.sc3.lang === "en" ? "Headphones only" : "Только наушники"
                    color: drawer.theme.accent
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                    font.bold: true
                }
            }
            Rectangle {
                visible: drawer.activeTab === "hw"
                height: 22
                width: hwBadge.implicitWidth + 16
                radius: 11
                color: drawer.theme.graphBg
                border.width: 1
                border.color: drawer.theme.drawerCardEdge
                Text {
                    id: hwBadge
                    anchors.centerIn: parent
                    text: drawer.t("common.readonly", "только просмотр")
                    color: drawer.theme.drawerDim
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                }
            }
            SmallBtn {
                objectName: "rtaToggleBtn"
                visible: drawer.activeTab === "pc"
                activeBtn: Boolean(drawer.sc3.rtaEnabled)
                enabledBtn: Boolean(drawer.sc3.audioPresent)
                text: drawer.t("eq.rta", "RTA")
                onClicked: {
                    if (drawer.sc3 && drawer.sc3.setRtaEnabled)
                        drawer.sc3.setRtaEnabled(!drawer.sc3.rtaEnabled);
                }
            }
            SmallBtn {
                objectName: "voiceCheckRecBtn"
                visible: drawer.activeTab === "pc"
                readonly property string vcState: String(drawer.sc3.voiceCheckState || "idle")
                activeBtn: vcState === "recording"
                danger: vcState === "recording"
                enabledBtn: vcState === "recording"
                    || (vcState === "idle" && Boolean(drawer.sc3.audioPresent) && drawer.sc3.live !== "on")
                text: vcState === "recording"
                    ? drawer.t("mic.voice_check.stop", "Стоп") + " " + Math.round((drawer.sc3.voiceCheckProgress || 0) * 100) + "%"
                    : drawer.t("mic.voice_check.record", "Тест 5 с")
                onClicked: {
                    if (!drawer.sc3) return;
                    if (vcState === "recording" && drawer.sc3.stopVoiceCheck)
                        drawer.sc3.stopVoiceCheck();
                    else if (drawer.sc3.startVoiceCheck)
                        drawer.sc3.startVoiceCheck();
                }
            }
            SmallBtn {
                objectName: "voiceCheckPlayBtn"
                visible: drawer.activeTab === "pc" && (Boolean(drawer.sc3.voiceCheckHasClip) || drawer.sc3.voiceCheckState === "playing")
                readonly property string vcState: String(drawer.sc3.voiceCheckState || "idle")
                activeBtn: vcState === "playing"
                enabledBtn: vcState === "playing"
                    || (vcState === "idle" && Boolean(drawer.sc3.voiceCheckHasClip) && drawer.sc3.live !== "on")
                text: vcState === "playing"
                    ? drawer.t("mic.voice_check.stop", "Стоп")
                    : drawer.t("mic.voice_check.play", "Повтор")
                onClicked: {
                    if (!drawer.sc3) return;
                    if (vcState === "playing" && drawer.sc3.stopVoiceCheck)
                        drawer.sc3.stopVoiceCheck();
                    else if (drawer.sc3.playVoiceCheck)
                        drawer.sc3.playVoiceCheck();
                }
            }
            SmallBtn {
                visible: drawer.isManualBatch && drawer.pendingCount > 0
                activeBtn: true
                text: drawer.t("common.apply", "Применить") + " (" + drawer.pendingCount + ")"
                onClicked: drawer.flushPending()
            }
            SmallBtn {
                visible: drawer.isManualBatch && drawer.pendingCount > 0
                text: drawer.t("common.reset", "Сбросить")
                onClicked: drawer.resetPending()
            }
        }
    }

    // =========================================================================
    // TAB: "pc"
    // =========================================================================
    Row {
        id: pcCards
        visible: drawer.activeTab === "pc"
        y: 36
        height: drawer.bodyHeight - 36
        spacing: 14
        readonly property real inner: drawer.innerWidth - 3 * spacing

        // Voice EQ (0xA2) -----------------------------------------------------
        Card {
            id: eqCard
            theme: drawer.theme
            width: pcCards.inner * 0.49
            height: pcCards.height
            title: drawer.t("eq.title", "Эквалайзер голоса")
            ready: drawer.eqData !== null
            badge: ready && drawer.eqData.on === false ? drawer.t("eq.off", "выкл") : drawer.t("eq.on", "вкл")
            badgeOn: drawer.eqData ? drawer.eqData.on !== false : false
            badgeInteractive: drawer.canWriteSafe && ready
            onBadgeClicked: {
                if (!drawer.canWriteSafe || !drawer.eqData) return;
                drawer.commitParams([["eq.on", drawer.eqData.on === false ? "on" : "off"]]);
            }

            Item {
                EqGraph {
                    id: eq
                    objectName: "micEqGraph"
                    theme: drawer.theme
                    bands: drawer.eqDraftBands !== null ? drawer.eqDraftBands : drawer.eqData.bands
                    selected: drawer.selectedSlot < 0 ? (drawer.eqData.selected ?? -1) : -1
                    selectedSlot: drawer.selectedSlot
                    editable: drawer.canWriteSafe
                    spectrum: drawer.sc3.rtaEnabled ? (drawer.sc3.rtaBins || []) : []
                    width: parent.width
                    height: 108
                    onBandSelected: slotN => drawer.selectedSlot = slotN
                    onBandEdited: (slotN, freq, gain, q) => {
                        const base = drawer.eqDraftBands !== null ? drawer.eqDraftBands : drawer.eqData.bands;
                        drawer.eqDraftBands = drawer.updateDraft(base, slotN, freq, gain, q);
                    }
                    onBandCommitted: (slotN, freq, gain, q) => {
                        const slot = drawer.slotObj(drawer.eqData, slotN);
                        const ch = [
                            ["eq." + slotN + ".freq", Math.round(freq)],
                            ["eq." + slotN + ".q", Math.round(q * 100) / 100]
                        ];
                        if (slot && drawer.isShaped(slot.kind))
                            ch.push(["eq." + slotN + ".gain", Math.round(gain * 10) / 10]);
                        drawer.commitParams(ch);
                        if (!drawer.isManualBatch) drawer.eqDraftBands = null;
                    }
                    onBandToggled: slotN => {
                        const slot = drawer.slotObj(drawer.eqData, slotN);
                        if (!slot || slot.empty) return;
                        drawer.commitParams([["eq." + slotN + ".on", slot.on ? "off" : "on"]]);
                    }
                    onSlotAdded: (freq, gain) => drawer.addBandAt(drawer.eqData, "eq", freq, gain)
                }

                // 10-slot chip grid
                Grid {
                    id: slotGrid
                    y: 114
                    width: parent.width
                    columns: 5
                    columnSpacing: 6
                    rowSpacing: 4
                    readonly property real cw: (width - 4 * columnSpacing) / 5
                    Repeater {
                        model: drawer.eqData.slots
                        delegate: Rectangle {
                            id: chip
                            required property var modelData
                            readonly property var slot: modelData
                            readonly property bool sel: drawer.selectedSlot === slot.n
                            width: slotGrid.cw
                            height: 42
                            radius: drawer.theme.uiRadius === 0 ? 0 : 5
                            color: sel ? Qt.alpha(drawer.theme.accent, 0.16)
                                 : slot.on ? Qt.alpha(drawer.theme.accent, 0.08) : "transparent"
                            border.width: sel ? 1.5 : 1
                            border.color: sel ? drawer.theme.accent
                                        : slot.on ? Qt.alpha(drawer.theme.accent, 0.55) : drawer.theme.drawerCardEdge
                            opacity: slot.on || sel ? 1 : slot.empty ? 0.45 : 0.65
                            Column {
                                x: 7
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: 0
                                Text {
                                    text: chip.slot.n + "  " + (chip.slot.empty ? "—" : chip.slot.freq)
                                    color: chip.slot.on || chip.sel ? drawer.theme.accent : drawer.theme.drawerText
                                    font.family: drawer.theme.fontValue
                                    font.pixelSize: drawer.ts - 1.5
                                    font.bold: true
                                }
                                Text {
                                    text: chip.slot.empty ? drawer.t("eq.empty", "пусто")
                                                          : chip.slot.name + (chip.slot.on ? "" : " · " + drawer.t("eq.off", "выкл"))
                                    color: drawer.theme.drawerDim
                                    font.family: drawer.theme.fontUi
                                    font.pixelSize: drawer.ts - 2.2
                                }
                                Text {
                                    visible: !chip.slot.empty
                                    text: (chip.slot.shaped ? chip.slot.gain.replace(" дБ", "") + " · " : "") + chip.slot.qText
                                    color: drawer.theme.drawerFaint
                                    font.family: drawer.theme.fontValue
                                    font.pixelSize: drawer.ts - 2.5
                                }
                            }
                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: drawer.selectedSlot = chip.slot.n
                            }
                        }
                    }
                }

                // Inline band editor bar
                Rectangle {
                    y: 204
                    width: parent.width
                    height: 40
                    radius: drawer.theme.uiRadius === 0 ? 0 : 5
                    color: drawer.theme.graphBg
                    border.width: 1
                    border.color: drawer.selectedSlot > 0 ? Qt.alpha(drawer.theme.accent, 0.4) : drawer.theme.drawerCardEdge

                    readonly property var selSlot: drawer.slotObj(drawer.eqData, drawer.selectedSlot)

                    Text {
                        visible: !parent.selSlot
                        anchors.centerIn: parent
                        text: drawer.canWriteSafe
                              ? (drawer.sc3.lang === "en"
                                 ? "Click a slot to edit or double-click plot to add"
                                 : "Выберите слот для правки или дважды щёлкните по графику")
                              : (drawer.sc3.lang === "en"
                                 ? "Enable write tier in Settings to edit EQ"
                                 : "Включите запись в настройках для правки EQ")
                        color: drawer.theme.drawerFaint
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - 1.5
                    }

                    Row {
                        id: bandEditorRow
                        visible: !!parent.selSlot
                        x: 6
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 5
                        readonly property var sl: parent.selSlot

                        SmallBtn {
                            anchors.verticalCenter: parent.verticalCenter
                            enabledBtn: drawer.canWriteSafe && !!bandEditorRow.sl && !bandEditorRow.sl.empty
                            activeBtn: !!bandEditorRow.sl && bandEditorRow.sl.on
                            implicitWidth: 46
                            text: bandEditorRow.sl ? (bandEditorRow.sl.n + ":" + (bandEditorRow.sl.on ? drawer.t("eq.on", "вкл") : drawer.t("eq.off", "выкл"))) : ""
                            onClicked: drawer.commitParams([["eq." + bandEditorRow.sl.n + ".on", bandEditorRow.sl.on ? "off" : "on"]])
                        }
                        SmallBtn {
                            anchors.verticalCenter: parent.verticalCenter
                            enabledBtn: drawer.canWriteSafe && !!bandEditorRow.sl
                            implicitWidth: 68
                            text: bandEditorRow.sl ? (bandEditorRow.sl.name || "пик") : ""
                            onClicked: drawer.cycleType("eq", bandEditorRow.sl)
                        }
                        // Freq
                        Row {
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 2
                            SmallBtn {
                                enabledBtn: drawer.canWriteSafe && !!bandEditorRow.sl && !bandEditorRow.sl.empty
                                implicitWidth: 18
                                text: "−"
                                onClicked: {
                                    const s = bandEditorRow.sl;
                                    const nf = Math.max(20, Math.round(s.f * 0.85));
                                    drawer.commitParams([["eq." + s.n + ".freq", nf]]);
                                }
                            }
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                width: 48
                                horizontalAlignment: Text.AlignHCenter
                                text: bandEditorRow.sl && !bandEditorRow.sl.empty ? drawer.fmtHz(bandEditorRow.sl.f) : "—"
                                color: drawer.theme.drawerText
                                font.family: drawer.theme.fontValue
                                font.pixelSize: drawer.ts - 2
                            }
                            SmallBtn {
                                enabledBtn: drawer.canWriteSafe && !!bandEditorRow.sl && !bandEditorRow.sl.empty
                                implicitWidth: 18
                                text: "+"
                                onClicked: {
                                    const s = bandEditorRow.sl;
                                    const nf = Math.min(20000, Math.round(s.f * 1.18));
                                    drawer.commitParams([["eq." + s.n + ".freq", nf]]);
                                }
                            }
                        }
                        // Q
                        Row {
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 2
                            SmallBtn {
                                enabledBtn: drawer.canWriteSafe && !!bandEditorRow.sl && !bandEditorRow.sl.empty
                                implicitWidth: 18
                                text: "−"
                                onClicked: {
                                    const s = bandEditorRow.sl;
                                    const nq = Math.max(0.3, Math.round((Number(s.q || 0.7) - 0.2) * 100) / 100);
                                    drawer.commitParams([["eq." + s.n + ".q", nq]]);
                                }
                            }
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                width: 38
                                horizontalAlignment: Text.AlignHCenter
                                text: bandEditorRow.sl && !bandEditorRow.sl.empty ? ("Q" + Number(bandEditorRow.sl.q || 0).toFixed(1)) : "Q—"
                                color: drawer.theme.drawerText
                                font.family: drawer.theme.fontValue
                                font.pixelSize: drawer.ts - 2
                            }
                            SmallBtn {
                                enabledBtn: drawer.canWriteSafe && !!bandEditorRow.sl && !bandEditorRow.sl.empty
                                implicitWidth: 18
                                text: "+"
                                onClicked: {
                                    const s = bandEditorRow.sl;
                                    const nq = Math.min(8.0, Math.round((Number(s.q || 0.7) + 0.2) * 100) / 100);
                                    drawer.commitParams([["eq." + s.n + ".q", nq]]);
                                }
                            }
                        }
                        // Gain
                        Row {
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 2
                            SmallBtn {
                                enabledBtn: drawer.canWriteSafe && !!bandEditorRow.sl && !bandEditorRow.sl.empty && bandEditorRow.sl.shaped
                                implicitWidth: 18
                                text: "−"
                                onClicked: {
                                    const s = bandEditorRow.sl;
                                    const ng = Math.max(-15, Math.round((Number(s.g || 0) - 0.5) * 10) / 10);
                                    drawer.commitParams([["eq." + s.n + ".gain", ng]]);
                                }
                            }
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                width: 38
                                horizontalAlignment: Text.AlignHCenter
                                text: bandEditorRow.sl && !bandEditorRow.sl.empty && bandEditorRow.sl.shaped
                                      ? drawer.dB(bandEditorRow.sl.g).replace(" дБ", "").replace(" dB", "") : "—"
                                color: drawer.theme.drawerText
                                font.family: drawer.theme.fontValue
                                font.pixelSize: drawer.ts - 2
                            }
                            SmallBtn {
                                enabledBtn: drawer.canWriteSafe && !!bandEditorRow.sl && !bandEditorRow.sl.empty && bandEditorRow.sl.shaped
                                implicitWidth: 18
                                text: "+"
                                onClicked: {
                                    const s = bandEditorRow.sl;
                                    const ng = Math.min(15, Math.round((Number(s.g || 0) + 0.5) * 10) / 10);
                                    drawer.commitParams([["eq." + s.n + ".gain", ng]]);
                                }
                            }
                        }
                        SmallBtn {
                            anchors.verticalCenter: parent.verticalCenter
                            enabledBtn: drawer.canWriteSafe && !!bandEditorRow.sl && !bandEditorRow.sl.empty
                            danger: true
                            implicitWidth: 48
                            text: drawer.sc3.lang === "en" ? "Clr" : "Сбр."
                            Accessible.name: drawer.t("eq.clear", "Очистить")
                            onClicked: {
                                const n = bandEditorRow.sl.n;
                                drawer.commitParams([
                                    ["eq." + n + ".on", "off"],
                                    ["eq." + n + ".freq", 0],
                                    ["eq." + n + ".q", 0],
                                    ["eq." + n + ".gain", 0]
                                ]);
                            }
                        }
                    }
                }

                // Voice EQ pregain (0xA2[1], -12..+6 dB) — completes 100% Tier 1 (dsp_safe) coverage
                ParamRow {
                    objectName: "eqPregainRow"
                    y: 250
                    theme: drawer.theme
                    width: parent.width
                    label: drawer.t("eq.pregain", "Предусиление")
                    value: drawer.dB(drawer.eqData.pregainDb || 0)
                    interactive: drawer.canWriteSafe
                    minVal: -12; maxVal: 6; step: 0.5
                    rawValue: Number(drawer.eqData.pregainDb || 0)
                    fraction: Math.max(0, Math.min(1, (rawValue + 12) / 18))
                    centre: 12 / 18
                    onValueCommitted: v => drawer.commitParams([["eq.pregain", Math.round(v * 2) / 2]])
                }
            }
        }

        // Gate (0x82) ---------------------------------------------------------
        Card {
            id: gateCard
            theme: drawer.theme
            width: pcCards.inner * 0.19
            height: pcCards.height
            title: drawer.t("gate.title", "Гейт")
            ready: drawer.gateData !== null
            badge: ready && drawer.gateData.on === false ? drawer.t("gate.off", "выкл") : drawer.t("gate.on", "вкл")
            badgeOn: drawer.gateData ? drawer.gateData.on !== false : false
            badgeInteractive: drawer.canWriteSafe && ready
            onBadgeClicked: {
                if (!drawer.canWriteSafe || !drawer.gateData) return;
                drawer.commitParams([["gate.on", drawer.gateData.on === false ? "on" : "off"]]);
            }

            Item {
                Item {
                    width: parent.width
                    height: 38
                    Text {
                        text: drawer.gateData.level ? drawer.t("gate.level", "Вход")
                            : (drawer.sc3.lang === "en" ? "Threshold scale −80…−20 dB" : "Порог на шкале −80…−20 дБ")
                        color: drawer.theme.drawerDim
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - (drawer.gateData.level ? 0.5 : 1.5)
                    }
                    Text {
                        visible: !!drawer.gateData.level
                        anchors.right: parent.right
                        text: drawer.gateData.level ? drawer.gateData.level.value : ""
                        color: drawer.theme.drawerText
                        font.family: drawer.theme.fontValue
                        font.pixelSize: drawer.ts
                        font.bold: true
                    }
                    Rectangle {
                        id: gateTrack
                        y: 22
                        width: parent.width
                        height: 8
                        radius: drawer.theme.uiRadius === 0 ? 0 : 2
                        color: drawer.theme.barTrack
                    }
                    Rectangle {
                        visible: !!drawer.gateData.level
                        y: gateTrack.y
                        width: gateTrack.width * (drawer.gateData.level ? drawer.gateData.level.fraction : 0)
                        height: gateTrack.height
                        radius: gateTrack.radius
                        gradient: Gradient {
                            orientation: Gradient.Horizontal
                            GradientStop { position: 0.0; color: Qt.alpha(drawer.theme.accent, 0.25) }
                            GradientStop { position: 1.0; color: drawer.theme.accent }
                        }
                    }
                    Rectangle {
                        visible: drawer.gateData.threshold !== undefined
                        x: gateTrack.width * (drawer.gateData.threshold || 0) - 1
                        y: gateTrack.y - 3
                        width: 2
                        height: gateTrack.height + 6
                        color: drawer.theme.drawerText
                    }
                }
                // Live interactive sliders when raw gate fields are available
                Column {
                    visible: !!drawer.gateData.raw
                    y: 48
                    width: parent.width
                    spacing: 6
                    readonly property var r: drawer.gateData.raw || ({})
                    ParamRow {
                        theme: drawer.theme
                        width: parent.width
                        label: drawer.t("gate.threshold", "Порог")
                        value: drawer.dB(parent.r.thresholdDb !== undefined ? parent.r.thresholdDb : -45)
                        interactive: drawer.canWriteSafe
                        minVal: -80; maxVal: -20; step: 1
                        rawValue: parent.r.thresholdDb !== undefined ? parent.r.thresholdDb : -45
                        fraction: (rawValue + 80) / 60
                        onValueCommitted: v => drawer.commitParams([["gate.threshold", Math.round(v)]])
                    }
                    ParamRow {
                        theme: drawer.theme
                        width: parent.width
                        label: drawer.t("gate.ratio", "Степень")
                        value: "1:" + Math.round(parent.r.ratio !== undefined ? parent.r.ratio : 2)
                        interactive: drawer.canWriteSafe
                        minVal: 1; maxVal: 10; step: 1
                        rawValue: parent.r.ratio !== undefined ? parent.r.ratio : 2
                        fraction: (rawValue - 1) / 9
                        onValueCommitted: v => drawer.commitParams([["gate.ratio", Math.round(v)]])
                    }
                    ParamRow {
                        theme: drawer.theme
                        width: parent.width
                        label: drawer.t("gate.attack", "Атака")
                        value: Math.round(parent.r.attackMs !== undefined ? parent.r.attackMs : 3) + " " + drawer.t("eq.unit.ms", "мс")
                        interactive: drawer.canWriteSafe
                        minVal: 1; maxVal: 100; step: 1
                        rawValue: parent.r.attackMs !== undefined ? parent.r.attackMs : 3
                        fraction: (rawValue - 1) / 99
                        onValueCommitted: v => drawer.commitParams([["gate.attack", Math.round(v)]])
                    }
                    ParamRow {
                        theme: drawer.theme
                        width: parent.width
                        label: drawer.t("gate.release", "Спад")
                        value: Math.round(parent.r.releaseMs !== undefined ? parent.r.releaseMs : 120) + " " + drawer.t("eq.unit.ms", "мс")
                        interactive: drawer.canWriteSafe
                        minVal: 10; maxVal: 2000; step: 10
                        rawValue: parent.r.releaseMs !== undefined ? parent.r.releaseMs : 120
                        fraction: (rawValue - 10) / 1990
                        onValueCommitted: v => drawer.commitParams([["gate.release", Math.round(v)]])
                    }
                }
                // Fallback read-only rows for DemoState mock-up
                Column {
                    visible: !drawer.gateData.raw
                    y: 48
                    width: parent.width
                    spacing: 4
                    Repeater {
                        model: drawer.gateData.rows || []
                        delegate: ParamRow {
                            required property var modelData
                            theme: drawer.theme
                            width: parent.width
                            row: modelData
                        }
                    }
                }
                Text {
                    y: parent.height - implicitHeight
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.sc3.lang === "en"
                          ? "Changing release triggers ~15 ms gate reinit."
                          : "Смена спада вызывает переинициализацию ~15 мс."
                    color: drawer.theme.drawerFaint
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2.5
                    lineHeight: 1.1
                }
            }
        }

        // Compressor (DRC note + jump to Monitor tab) -----------------------
        Card {
            id: compCard
            theme: drawer.theme
            width: pcCards.inner * 0.16
            height: pcCards.height
            title: drawer.t("drc.title", "Компрессор")
            ready: drawer.compData !== null
            pendingText: drawer.sc3.connected ? (drawer.sc3.lang === "en" ? "monitor only" : "нет на пути в ПК")
                                              : drawer.t("common.later", "Загрузка…")
            pendingNote: drawer.sc3.connected
                         ? (drawer.sc3.lang === "en"
                            ? "V22: DRC 0x9F is DAC-only (not USB); 0x9E affects headphones only."
                            : "V22: DRC 0x9F только на DAC (не USB); 0x9E — только в мониторе.")
                         : ""
            badge: ready && drawer.compData.on === false ? drawer.t("drc.off", "выкл") : drawer.t("drc.on", "вкл")
            badgeOn: drawer.compData ? drawer.compData.on !== false : false

            Item {
                CompGraph {
                    id: compGraph
                    theme: drawer.theme
                    threshold: drawer.compData.threshold
                    ratio: drawer.compData.ratio
                    knee: drawer.compData.knee
                    input: drawer.compData.input
                    width: 72
                    height: 72
                }
                Column {
                    x: compGraph.width + 10
                    width: parent.width - x
                    spacing: 2
                    Text {
                        text: drawer.sc3.lang === "en" ? "Reduction" : "Сжатие"
                        color: drawer.theme.drawerDim
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - 1.5
                    }
                    Text {
                        text: drawer.compData.reduction.value
                        color: drawer.theme.accent
                        font.family: drawer.theme.fontValue
                        font.pixelSize: drawer.ts + 5
                        font.bold: true
                    }
                }
                Grid {
                    y: compGraph.height + 8
                    width: parent.width
                    columns: 2
                    columnSpacing: 10
                    rowSpacing: 1
                    readonly property real cw: (width - columnSpacing) / 2
                    Repeater {
                        model: drawer.compData.rows || []
                        delegate: ParamRow {
                            required property var modelData
                            theme: drawer.theme
                            width: parent.cw
                            row: modelData
                        }
                    }
                }
                SmallBtn {
                    y: parent.height - height
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: drawer.sc3.lang === "en" ? "Open Monitor →" : "Вкладка «Монитор» →"
                    onClicked: drawer.activeTab = "mon"
                }
            }
        }

        // MIC Trim (0xAC) -----------------------------------------------------
        Card {
            id: gainCard
            theme: drawer.theme
            width: pcCards.inner * 0.16
            height: pcCards.height
            title: drawer.t("mic.trim_title", "Поправка MIC")
            ready: drawer.gainData !== null

            Item {
                id: gainBody
                readonly property real curDb: drawer.gainData.db !== undefined ? Number(drawer.gainData.db) : Number(drawer.sc3.trimMic || 0)
                property real dragDb: curDb
                readonly property real shownDb: trimArea.pressed ? dragDb : curDb
                readonly property real lo: -20
                readonly property real hi: 10
                readonly property real frac: Math.max(0, Math.min(1, (shownDb - lo) / (hi - lo)))
                readonly property real centreFrac: -lo / (hi - lo)

                Text {
                    text: drawer.dB(gainBody.shownDb)
                    color: trimArea.pressed ? drawer.theme.accent : drawer.theme.drawerText
                    font.family: drawer.theme.fontValue
                    font.pixelSize: drawer.ts + 11
                    font.bold: true
                    font.features: { "tnum": 1 }
                }
                Text {
                    y: 36
                    width: parent.width
                    text: drawer.t("mic.trim_pc_note", "Сухой голос в USB после ползунка")
                    wrapMode: Text.WordWrap
                    color: drawer.theme.drawerDim
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 1.5
                    lineHeight: 1.1
                }
                Column {
                    visible: drawer.gainData.peak !== undefined
                    y: 86
                    spacing: 1
                    Text {
                        text: drawer.t("mic.peak_now", "Пик")
                        color: drawer.theme.drawerDim
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - 1
                    }
                    Text {
                        text: drawer.gainData.peak || ""
                        color: drawer.theme.drawerText
                        font.family: drawer.theme.fontValue
                        font.pixelSize: drawer.ts + 1
                        font.bold: true
                    }
                }
                Text {
                    y: 136
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.sc3.lang === "en"
                          ? "Warning: 0xB0 adds +5 dB after 0xAC with no limiter."
                          : "Внимание: после 0xAC идёт 0xB0 (+5 дБ) без лимитера."
                    color: drawer.theme.accent
                    opacity: 0.85
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                    lineHeight: 1.15
                }
                // Bipolar interactive slider (-20..+10 dB, step 0.5, dblclick -> 0 dB)
                Item {
                    id: gainBar
                    y: parent.height - 50
                    width: parent.width
                    height: 44
                    Rectangle {
                        id: gainTrack
                        y: 6
                        width: parent.width
                        height: 6
                        radius: drawer.theme.uiRadius === 0 ? 0 : 3
                        color: drawer.theme.barTrack
                    }
                    Rectangle {
                        x: gainTrack.width * Math.min(gainBody.centreFrac, gainBody.frac)
                        y: gainTrack.y
                        width: Math.max(2, gainTrack.width * Math.abs(gainBody.frac - gainBody.centreFrac))
                        height: gainTrack.height
                        color: drawer.theme.accent
                    }
                    Rectangle {
                        x: gainTrack.width * gainBody.frac - width / 2
                        y: 2
                        width: 14
                        height: 14
                        radius: 7
                        color: trimArea.pressed ? drawer.theme.accentLight : drawer.theme.accent
                        border.width: 1
                        border.color: drawer.theme.graphBg
                    }
                    Text { x: 0; y: 20; text: "−20"; color: drawer.theme.drawerFaint; font.family: drawer.theme.fontValue; font.pixelSize: 11 }
                    Text { x: gainTrack.width * gainBody.centreFrac - implicitWidth / 2; y: 20; text: "0"; color: drawer.theme.drawerFaint; font.family: drawer.theme.fontValue; font.pixelSize: 11 }
                    Text { anchors.right: parent.right; y: 20; text: "+10"; color: drawer.theme.drawerFaint; font.family: drawer.theme.fontValue; font.pixelSize: 11 }

                    MouseArea {
                        id: trimArea
                        property real wheelAccum: 0
                        x: 0; y: 0; width: parent.width; height: 22
                        enabled: drawer.canWriteSafe
                        hoverEnabled: true
                        preventStealing: true
                        cursorShape: drawer.canWriteSafe ? Qt.PointingHandCursor : Qt.ArrowCursor
                        function valAt(x) {
                            const f = Math.max(0, Math.min(1, x / Math.max(1, gainTrack.width)));
                            return Math.max(-20, Math.min(10, Math.round((-20 + f * 30) * 2) / 2));
                        }
                        onPressed: mouse => gainBody.dragDb = valAt(mouse.x)
                        onPositionChanged: mouse => { if (pressed) gainBody.dragDb = valAt(mouse.x); }
                        onReleased: mouse => {
                            const v = valAt(mouse.x);
                            gainBody.dragDb = v;
                            drawer.commitParams([["mic.trim", v]]);
                        }
                        onDoubleClicked: {
                            gainBody.dragDb = 0;
                            drawer.commitParams([["mic.trim", 0]]);
                        }
                        onWheel: wheel => {
                            wheelAccum += wheel.angleDelta.y;
                            const notches = wheelAccum >= 0 ? Math.floor(wheelAccum / 120) : Math.ceil(wheelAccum / 120);
                            if (notches !== 0) {
                                wheelAccum -= notches * 120;
                                const nv = Math.max(-20, Math.min(10, Math.round((gainBody.curDb + notches * 0.5) * 2) / 2));
                                if (Math.abs(nv - gainBody.curDb) >= 0.01)
                                    drawer.commitParams([["mic.trim", nv]]);
                            }
                            wheel.accepted = true;
                        }
                    }
                }
            }
        }
    }

    // Small action button under compCard when compCard is pending (live app)
    SmallBtn {
        visible: drawer.activeTab === "pc" && !compCard.ready
        x: pcCards.x + eqCard.width + gateCard.width + 2 * pcCards.spacing + (compCard.width - width) / 2
        y: pcCards.y + pcCards.height - height - 22
        z: 2
        text: drawer.sc3.lang === "en" ? "Monitor tab →" : "К монитору →"
        onClicked: drawer.activeTab = "mon"
    }

    // =========================================================================
    // TAB: "mon" (Headphones only)
    // =========================================================================
    Row {
        id: monCards
        visible: drawer.activeTab === "mon"
        y: 36
        height: drawer.bodyHeight - 36
        spacing: 14
        readonly property real inner: drawer.innerWidth - 2 * spacing

        Card {
            theme: drawer.theme
            width: monCards.inner * 0.37
            height: monCards.height
            title: drawer.t("mic.mon_eq_title", "EQ монитора") + " (0xA5)"
            ready: drawer.monEqData !== null
            badge: ready && drawer.monEqData.on === false ? drawer.t("eq.off", "выкл") : drawer.t("eq.on", "вкл")
            badgeOn: drawer.monEqData ? drawer.monEqData.on !== false : false
            badgeInteractive: drawer.canWriteFull && ready
            pendingText: drawer.t("common.later", "Загрузка…")
            pendingNote: drawer.sc3.lang === "en" ? "Reading node 0xA5…" : "Чтение узла 0xA5…"
            onBadgeClicked: drawer.commitParams([["mon_eq.on", drawer.monEqData.on === false ? "on" : "off"]])

            Item {
                EqGraph {
                    theme: drawer.theme
                    width: parent.width
                    height: 170
                    bands: drawer.monEqDraftBands !== null ? drawer.monEqDraftBands : drawer.monEqData.bands
                    editable: drawer.canWriteFull
                    onBandEdited: (slotN, freq, gain, q) => {
                        const base = drawer.monEqDraftBands !== null ? drawer.monEqDraftBands : drawer.monEqData.bands;
                        drawer.monEqDraftBands = drawer.updateDraft(base, slotN, freq, gain, q);
                    }
                    onBandCommitted: (slotN, freq, gain, q) => {
                        const slot = drawer.slotObj(drawer.monEqData, slotN);
                        const ch = [
                            ["mon_eq." + slotN + ".freq", Math.round(freq)],
                            ["mon_eq." + slotN + ".q", Math.round(q * 100) / 100]
                        ];
                        if (slot && drawer.isShaped(slot.kind))
                            ch.push(["mon_eq." + slotN + ".gain", Math.round(gain * 10) / 10]);
                        drawer.commitParams(ch);
                        if (!drawer.isManualBatch) drawer.monEqDraftBands = null;
                    }
                    onBandToggled: slotN => {
                        const slot = drawer.slotObj(drawer.monEqData, slotN);
                        if (!slot || slot.empty) return;
                        drawer.commitParams([["mon_eq." + slotN + ".on", slot.on ? "off" : "on"]]);
                    }
                    onSlotAdded: (freq, gain) => drawer.addBandAt(drawer.monEqData, "mon_eq", freq, gain)
                }
                ParamRow {
                    objectName: "monEqPregainRow"
                    y: 178
                    theme: drawer.theme
                    width: parent.width
                    label: drawer.t("eq.pregain", "Предусиление")
                    value: drawer.dB(drawer.monEqData.pregainDb || 0)
                    interactive: drawer.canWriteFull
                    minVal: -12; maxVal: 6; step: 0.5
                    rawValue: Number(drawer.monEqData.pregainDb || 0)
                    fraction: Math.max(0, Math.min(1, (rawValue + 12) / 18))
                    centre: 12 / 18
                    onValueCommitted: v => drawer.commitParams([["mon_eq.pregain", Math.round(v * 2) / 2]])
                }
                Text {
                    y: 222
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.canWriteFull
                          ? (drawer.sc3.lang === "en" ? "Monitor EQ affects headphones only." : "EQ монитора влияет только на наушники.")
                          : drawer.t("tier.blocked", "Требуется уровень «{tier}»").replace("{tier}", "dsp_full")
                    color: drawer.theme.drawerDim
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 1.5
                }
            }
        }

        Card {
            theme: drawer.theme
            width: monCards.inner * 0.28
            height: monCards.height
            title: drawer.t("drc.mon_title", "DRC монитора") + " (0x9E)"
            ready: drawer.drcMonData !== null
            badge: ready && drawer.drcMonData.on === false ? drawer.t("drc.off", "выкл") : drawer.t("drc.on", "вкл")
            badgeOn: drawer.drcMonData ? drawer.drcMonData.on !== false : false
            badgeInteractive: drawer.canWriteFull && ready
            pendingNote: drawer.sc3.lang === "en" ? "Reading node 0x9E…" : "Чтение узла 0x9E…"
            onBadgeClicked: drawer.commitParams([["drc_mon.on", drawer.drcMonData.on === false ? "on" : "off"]])

            Item {
                Row {
                    id: drcBandBar
                    width: parent.width
                    spacing: 4
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: drawer.t("drc.band", "Полоса")
                        color: drawer.theme.drawerDim
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - 2
                    }
                    Repeater {
                        model: [{ i: 0, label: "L" }, { i: 1, label: "M" }, { i: 2, label: "H" }]
                        delegate: SmallBtn {
                            required property var modelData
                            objectName: "drcBandBtn-" + modelData.label
                            implicitWidth: 28
                            activeBtn: drawer.drcBand === modelData.i
                            text: modelData.label
                            onClicked: drawer.drcBand = modelData.i
                        }
                    }
                }
                Flickable {
                    y: 28
                    width: parent.width
                    height: parent.height - 54
                    contentWidth: width
                    contentHeight: drcCol.implicitHeight
                    clip: true
                    Column {
                        id: drcCol
                        width: parent.width
                        spacing: 3
                        readonly property var d: drawer.drcMonData
                        readonly property int bi: drawer.drcBand
                        readonly property string bTag: bi === 0 ? "L" : bi === 1 ? "M" : "H"
                        ParamRow {
                            theme: drawer.theme; width: parent.width
                            label: drawer.t("drc.fc", "Частота раздела")
                            value: drawer.fmtHz(parent.d.fc || 0)
                            interactive: drawer.canWriteFull
                            minVal: 100; maxVal: 10000; step: 50
                            rawValue: parent.d.fc || 0
                            fraction: Math.max(0, Math.min(1, rawValue / 10000))
                            onValueCommitted: v => drawer.commitParams([["drc_mon.fc", Math.round(v)]])
                        }
                        ParamRow {
                            theme: drawer.theme; width: parent.width
                            label: drawer.t("drc.mode", "Режим")
                            value: String(parent.d.mode || 0)
                            interactive: drawer.canWriteFull
                            minVal: 0; maxVal: 4; step: 1
                            rawValue: parent.d.mode || 0
                            fraction: Math.max(0, Math.min(1, rawValue / 4))
                            onValueCommitted: v => drawer.commitParams([["drc_mon.mode", Math.round(v)]])
                        }
                        ParamRow {
                            theme: drawer.theme; width: parent.width
                            label: "Q (" + parent.bTag + ")"
                            value: Number(parent.d.q && parent.d.q.length > parent.bi ? parent.d.q[parent.bi] : 0.7).toFixed(2)
                            interactive: drawer.canWriteFull
                            minVal: 0.3; maxVal: 8.0; step: 0.1
                            rawValue: parent.d.q && parent.d.q.length > parent.bi ? parent.d.q[parent.bi] : 0.7
                            fraction: Math.max(0, Math.min(1, (rawValue - 0.3) / 7.7))
                            onValueCommitted: v => {
                                const arr = (parent.d.q || [0.7, 0.7, 0.7]).slice(0, 3);
                                arr[parent.bi] = Math.round(v * 100) / 100;
                                drawer.commitParams([["drc_mon.q", arr]]);
                            }
                        }
                        ParamRow {
                            theme: drawer.theme; width: parent.width
                            label: drawer.t("drc.threshold", "Порог") + " (" + parent.bTag + ")"
                            value: drawer.dB(parent.d.threshold && parent.d.threshold.length > parent.bi ? parent.d.threshold[parent.bi] : -20)
                            interactive: drawer.canWriteFull
                            minVal: -80; maxVal: 0; step: 1
                            rawValue: parent.d.threshold && parent.d.threshold.length > parent.bi ? parent.d.threshold[parent.bi] : -20
                            fraction: (rawValue + 80) / 80
                            onValueCommitted: v => {
                                const arr = (parent.d.threshold || [-20, -20, -20]).slice(0, 3);
                                arr[parent.bi] = Math.round(v);
                                drawer.commitParams([["drc_mon.threshold", arr]]);
                            }
                        }
                        ParamRow {
                            theme: drawer.theme; width: parent.width
                            label: drawer.t("drc.ratio", "Степень сжатия") + " (" + parent.bTag + ")"
                            value: Math.round(parent.d.ratio && parent.d.ratio.length > parent.bi ? parent.d.ratio[parent.bi] : 2) + ":1"
                            interactive: drawer.canWriteFull
                            minVal: 1; maxVal: 100; step: 1
                            rawValue: parent.d.ratio && parent.d.ratio.length > parent.bi ? parent.d.ratio[parent.bi] : 2
                            fraction: (rawValue - 1) / 99
                            onValueCommitted: v => {
                                const arr = (parent.d.ratio || [2, 2, 2]).slice(0, 3);
                                arr[parent.bi] = Math.round(v);
                                drawer.commitParams([["drc_mon.ratio", arr]]);
                            }
                        }
                        ParamRow {
                            theme: drawer.theme; width: parent.width
                            label: drawer.t("drc.attack", "Атака") + " (" + parent.bTag + ")"
                            value: Math.round(parent.d.attack && parent.d.attack.length > parent.bi ? parent.d.attack[parent.bi] : 10) + " " + drawer.t("eq.unit.ms", "мс")
                            interactive: drawer.canWriteFull
                            minVal: 1; maxVal: 500; step: 1
                            rawValue: parent.d.attack && parent.d.attack.length > parent.bi ? parent.d.attack[parent.bi] : 10
                            fraction: rawValue / 500
                            onValueCommitted: v => {
                                const arr = (parent.d.attack || [10, 10, 10]).slice(0, 3);
                                arr[parent.bi] = Math.round(v);
                                drawer.commitParams([["drc_mon.attack", arr]]);
                            }
                        }
                        ParamRow {
                            theme: drawer.theme; width: parent.width
                            label: drawer.t("drc.release", "Спад") + " (" + parent.bTag + ")"
                            value: Math.round(parent.d.release && parent.d.release.length > parent.bi ? parent.d.release[parent.bi] : 100) + " " + drawer.t("eq.unit.ms", "мс")
                            interactive: drawer.canWriteFull
                            minVal: 10; maxVal: 2000; step: 10
                            rawValue: parent.d.release && parent.d.release.length > parent.bi ? parent.d.release[parent.bi] : 100
                            fraction: rawValue / 2000
                            onValueCommitted: v => {
                                const arr = (parent.d.release || [100, 100, 100]).slice(0, 3);
                                arr[parent.bi] = Math.round(v);
                                drawer.commitParams([["drc_mon.release", arr]]);
                            }
                        }
                        ParamRow {
                            theme: drawer.theme; width: parent.width
                            label: drawer.t("drc.pregain1", "Подъём 1")
                            value: drawer.dB(parent.d.pregain && parent.d.pregain.length && parent.d.pregain[0] !== null ? parent.d.pregain[0] : 0)
                            interactive: drawer.canWriteFull
                            minVal: -20; maxVal: 6; step: 0.5
                            rawValue: parent.d.pregain && parent.d.pregain.length && parent.d.pregain[0] !== null ? parent.d.pregain[0] : 0
                            fraction: (rawValue + 20) / 26
                            centre: 20 / 26
                            onValueCommitted: v => {
                                const p2 = parent.d.pregain && parent.d.pregain.length > 1 && parent.d.pregain[1] !== null ? parent.d.pregain[1] : 0;
                                drawer.commitParams([["drc_mon.pregain", [Math.round(v * 2) / 2, p2]]]);
                            }
                        }
                        ParamRow {
                            theme: drawer.theme; width: parent.width
                            label: drawer.t("drc.pregain2", "Подъём 2")
                            value: drawer.dB(parent.d.pregain && parent.d.pregain.length > 1 && parent.d.pregain[1] !== null ? parent.d.pregain[1] : 0)
                            interactive: drawer.canWriteFull
                            minVal: -20; maxVal: 6; step: 0.5
                            rawValue: parent.d.pregain && parent.d.pregain.length > 1 && parent.d.pregain[1] !== null ? parent.d.pregain[1] : 0
                            fraction: (rawValue + 20) / 26
                            centre: 20 / 26
                            onValueCommitted: v => {
                                const p1 = parent.d.pregain && parent.d.pregain.length > 0 && parent.d.pregain[0] !== null ? parent.d.pregain[0] : 0;
                                drawer.commitParams([["drc_mon.pregain", [p1, Math.round(v * 2) / 2]]]);
                            }
                        }
                    }
                }
                Text {
                    y: parent.height - implicitHeight
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.canWriteFull
                          ? drawer.t("drc.mon_only_note", "DRC микрофона работает только в мониторе.")
                          : drawer.t("tier.blocked", "Требуется уровень «{tier}»").replace("{tier}", "dsp_full")
                    color: drawer.theme.drawerFaint
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                }
            }
        }

        Card {
            theme: drawer.theme
            width: monCards.inner * 0.35
            height: monCards.height
            title: drawer.t("mic.rec_eq_title", "Post-EQ") + " (0xA6)"
            ready: drawer.recEqData !== null
            badge: ready && drawer.recEqData.on === false ? drawer.t("eq.off", "выкл") : drawer.t("eq.on", "вкл")
            badgeOn: drawer.recEqData ? drawer.recEqData.on !== false : false
            badgeInteractive: drawer.canWriteFull && ready
            pendingNote: drawer.sc3.lang === "en" ? "Reading node 0xA6…" : "Чтение узла 0xA6…"
            onBadgeClicked: drawer.commitParams([["rec_eq.on", drawer.recEqData.on === false ? "on" : "off"]])

            Item {
                EqGraph {
                    theme: drawer.theme
                    width: parent.width
                    height: 170
                    bands: drawer.recEqDraftBands !== null ? drawer.recEqDraftBands : drawer.recEqData.bands
                    editable: drawer.canWriteFull
                    onBandEdited: (slotN, freq, gain, q) => {
                        const base = drawer.recEqDraftBands !== null ? drawer.recEqDraftBands : drawer.recEqData.bands;
                        drawer.recEqDraftBands = drawer.updateDraft(base, slotN, freq, gain, q);
                    }
                    onBandCommitted: (slotN, freq, gain, q) => {
                        const slot = drawer.slotObj(drawer.recEqData, slotN);
                        const ch = [
                            ["rec_eq." + slotN + ".freq", Math.round(freq)],
                            ["rec_eq." + slotN + ".q", Math.round(q * 100) / 100]
                        ];
                        if (slot && drawer.isShaped(slot.kind))
                            ch.push(["rec_eq." + slotN + ".gain", Math.round(gain * 10) / 10]);
                        drawer.commitParams(ch);
                        if (!drawer.isManualBatch) drawer.recEqDraftBands = null;
                    }
                    onBandToggled: slotN => {
                        const slot = drawer.slotObj(drawer.recEqData, slotN);
                        if (!slot || slot.empty) return;
                        drawer.commitParams([["rec_eq." + slotN + ".on", slot.on ? "off" : "on"]]);
                    }
                    onSlotAdded: (freq, gain) => drawer.addBandAt(drawer.recEqData, "rec_eq", freq, gain)
                }
                ParamRow {
                    objectName: "recEqPregainRow"
                    y: 178
                    theme: drawer.theme
                    width: parent.width
                    label: drawer.t("eq.pregain", "Предусиление")
                    value: drawer.dB(drawer.recEqData.pregainDb || 0)
                    interactive: drawer.canWriteFull
                    minVal: -12; maxVal: 6; step: 0.5
                    rawValue: Number(drawer.recEqData.pregainDb || 0)
                    fraction: Math.max(0, Math.min(1, (rawValue + 12) / 18))
                    centre: 12 / 18
                    onValueCommitted: v => drawer.commitParams([["rec_eq.pregain", Math.round(v * 2) / 2]])
                }
                Text {
                    y: 222
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.sc3.lang === "en"
                          ? "Post-EQ (0xA6): V22 routes it to internal DAC only (not USB capture)."
                          : "Post-EQ (0xA6): в V22 идёт только на внутренний DAC (не в USB-запись)."
                    color: drawer.theme.drawerDim
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 1.5
                }
            }
        }
    }

    // =========================================================================
    // TAB: "hw" (Strictly READ-ONLY PGA1 0x06, ADC1 0x07, AGC1 0x08)
    // =========================================================================
    Row {
        id: hwCards
        visible: drawer.activeTab === "hw"
        y: 36
        height: drawer.bodyHeight - 36
        spacing: 14
        readonly property real inner: drawer.innerWidth - 2 * spacing

        component KvRow: Item {
            property string k: ""
            property string v: ""
            width: parent ? parent.width : 100
            height: 24
            Text {
                text: parent.k
                color: drawer.theme.drawerDim
                font.family: drawer.theme.fontUi
                font.pixelSize: drawer.ts - 1
            }
            Text {
                anchors.right: parent.right
                text: parent.v
                color: drawer.theme.drawerText
                font.family: drawer.theme.fontValue
                font.pixelSize: drawer.ts - 0.5
                font.bold: true
            }
            Rectangle {
                anchors.bottom: parent.bottom
                width: parent.width
                height: 1
                color: drawer.theme.graphGrid
            }
        }

        Card {
            theme: drawer.theme
            width: hwCards.inner / 3
            height: hwCards.height
            title: drawer.t("mic.hw.pga", "Предусилитель PGA") + " (0x06)"
            ready: !!(drawer.hwData && drawer.hwData.pga1)
            pendingNote: drawer.t("mic.hw.readonly_note", "Только чтение — блоки 0x06–0x08")

            Item {
                Column {
                    width: parent.width
                    spacing: 4
                    readonly property var p: drawer.hwData.pga1
                    KvRow { k: drawer.t("mic.hw.mic1_gain", "Усиление MIC1"); v: (parent.p.mic1GainDb !== null && parent.p.mic1GainDb !== undefined ? drawer.dB(parent.p.mic1GainDb) : "?") + (parent.p.mic1En ? "" : drawer.t("unit.off_paren", " (выкл)")) }
                    KvRow { k: drawer.t("mic.hw.mic1_boost", "Буст MIC1"); v: String(parent.p.mic1Boost || "—") }
                    KvRow { k: drawer.t("mic.hw.mic2_gain", "Усиление MIC2"); v: (parent.p.mic2GainDb !== null && parent.p.mic2GainDb !== undefined ? drawer.dB(parent.p.mic2GainDb) : "?") + (parent.p.mic2En ? "" : drawer.t("unit.off_paren", " (выкл)")) }
                    KvRow { k: drawer.t("mic.hw.mic2_boost", "Буст MIC2"); v: String(parent.p.mic2Boost || "—") }
                    KvRow { k: "Line select"; v: String(parent.p.micLineSel) }
                    KvRow { k: "Pins (MIC1 / MIC2)"; v: String(parent.p.mic1Pin) + " / " + String(parent.p.mic2Pin) }
                }
            }
        }

        Card {
            theme: drawer.theme
            width: hwCards.inner / 3
            height: hwCards.height
            title: drawer.t("mic.hw.adc", "АЦП") + " (0x07)"
            ready: !!(drawer.hwData && drawer.hwData.adc)
            pendingNote: drawer.t("mic.hw.readonly_note", "Только чтение — блоки 0x06–0x08")

            Item {
                Column {
                    width: parent.width
                    spacing: 4
                    readonly property var a: drawer.hwData.adc
                    KvRow { k: drawer.t("mic.hw.adc_vol_l", "Громкость Л"); v: parent.a.volLDb !== null && parent.a.volLDb !== undefined ? drawer.dB(parent.a.volLDb) : "−∞" }
                    KvRow { k: drawer.t("mic.hw.adc_vol_r", "Громкость П"); v: parent.a.volRDb !== null && parent.a.volRDb !== undefined ? drawer.dB(parent.a.volRDb) : "−∞" }
                    KvRow { k: drawer.t("mic.hw.adc_sr", "Частота дискретизации"); v: parent.a.sampleRate ? parent.a.sampleRate + " Hz" : "?" }
                    KvRow { k: drawer.t("mic.hw.adc_hpf", "Фильтр ВЧ (HPF)"); v: String(parent.a.hpf || "—") }
                    KvRow { k: drawer.t("mic.hw.adc_dc_blocker", "Блокер DC"); v: parent.a.dcBlocker ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл.") }
                    KvRow { k: drawer.t("mic.hw.adc_mute", "Флаг mute АЦП"); v: parent.a.mute ? drawer.t("common.yes", "Да") : drawer.t("common.no", "Нет") }
                }
                Text {
                    y: parent.height - implicitHeight
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.sc3.lang === "en"
                          ? "Block 0x07 controls hardware fader volume and is blocked from writes for safety."
                          : "Блок 0x07 хранит аппаратную громкость ползунка — запись в него заблокирована для безопасности."
                    color: drawer.theme.accent
                    opacity: 0.85
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                    lineHeight: 1.15
                }
            }
        }

        Card {
            theme: drawer.theme
            width: hwCards.inner / 3
            height: hwCards.height
            title: drawer.t("mic.hw.agc", "АРУ (AGC)") + " (0x08)"
            ready: !!(drawer.hwData && drawer.hwData.agc)
            pendingNote: drawer.t("mic.hw.readonly_note", "Только чтение — блоки 0x06–0x08")

            Item {
                Column {
                    width: parent.width
                    spacing: 4
                    readonly property var g: drawer.hwData.agc
                    KvRow { k: drawer.t("mic.hw.agc_mode", "Режим"); v: parent.g.enabled ? String(parent.g.mode) : drawer.t("common.off", "Выкл.") }
                    KvRow { k: drawer.t("mic.hw.agc_target", "Целевой уровень"); v: String(parent.g.targetLevel) }
                    KvRow { k: drawer.t("mic.hw.agc_max_level", "Макс. уровень"); v: String(parent.g.maxLevel) }
                    KvRow { k: drawer.t("mic.hw.agc_gain_range", "Диапазон усиления"); v: String(parent.g.minGain) + " … " + String(parent.g.maxGain) }
                    KvRow { k: drawer.t("mic.hw.agc_gate", "Гейт AGC"); v: (parent.g.gateEn ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл.")) + " · " + String(parent.g.gateThreshold) }
                }
            }
        }
    }
}
