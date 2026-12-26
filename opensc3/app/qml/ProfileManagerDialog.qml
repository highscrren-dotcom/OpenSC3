import QtQuick

// Modal Profile Manager dialog:
//   - Two tabs: Profiles list (CRUD, diff, clone, rename, metadata, TOML import/export) & Write History / Undo
//   - Real async profileActionStatus / profileActionError feedback (never fakes success or wipes form on error)
//   - 2-step delete confirmation using profile.delete_confirm
//   - Save new profile form with dsp_safe / dsp_full tier selector and Enter submit
//   - Capture factory snapshot + A/B slot B selector
Item {
    id: dlg
    required property Tokens theme
    required property QtObject sc3
    property bool focusSaveProfile: false
    signal closeRequested()

    property string activeTab: "profiles"
    property string slugInput: ""
    property string titleInput: ""
    property string saveTier: "dsp_safe"
    property string slugError: ""

    property string diffSlug: ""
    property string diffTitle: ""
    property var diffRows: []

    property bool importOpen: false
    property string importText: ""
    property string importSlugHint: ""
    property string importError: ""

    property string deleteConfirmSlug: ""

    property string renameSlug: ""
    property string renameOldTitle: ""
    property string renameNewSlug: ""
    property string renameNewTitle: ""
    property string renameError: ""

    property string metaSlug: ""
    property string metaTitle: ""
    property string metaDesc: ""
    property string metaNotes: ""
    property string metaError: ""

    property string statusBanner: ""
    property bool statusIsError: false
    property string pendingActionKind: ""   // "save" | "clone" | "delete" | "rename" | "meta" | ""

    readonly property string actionStatus: String(dlg.sc3.profileActionStatus || "")
    readonly property string actionError: String(dlg.sc3.profileActionError || "")
    readonly property bool actionPending: actionStatus === "pending"

    onActionStatusChanged: {
        if (actionStatus === "ok") {
            dlg._finishPendingOk();
        } else if (actionStatus === "error") {
            dlg._finishPendingError(actionError);
        }
    }
    onActionErrorChanged: {
        if (actionStatus === "error" && actionError !== "") {
            dlg.showBanner(actionError, true);
            if (dlg.pendingActionKind === "rename") dlg.renameError = actionError;
            if (dlg.pendingActionKind === "meta") dlg.metaError = actionError;
        }
    }

    function _finishPendingOk() {
        const kind = dlg.pendingActionKind;
        dlg.pendingActionKind = "";
        if (kind === "save") {
            dlg.slugInput = "";
            dlg.titleInput = "";
            dlg.slugError = "";
            dlg.showBanner(dlg.t("profile.action_saved", "Профиль сохранён"), false);
        } else if (kind === "clone") {
            dlg.showBanner(dlg.t("profile.cloned", "Профиль продублирован"), false);
        } else if (kind === "delete") {
            dlg.deleteConfirmSlug = "";
            dlg.showBanner(dlg.t("profile.action_deleted", "Профиль удалён"), false);
        } else if (kind === "rename") {
            dlg.renameSlug = "";
            dlg.renameError = "";
            dlg.showBanner(dlg.t("profile.action_renamed", "Профиль переименован"), false);
        } else if (kind === "meta") {
            dlg.metaSlug = "";
            dlg.metaError = "";
            dlg.showBanner(dlg.t("profile.action_updated", "Метаданные обновлены"), false);
        }
    }

    function _finishPendingError(err) {
        const kind = dlg.pendingActionKind;
        dlg.pendingActionKind = "";
        const msg = err || dlg.t("common.error", "Ошибка");
        if (kind === "save") dlg.slugError = msg;
        if (kind === "rename") dlg.renameError = msg;
        if (kind === "meta") dlg.metaError = msg;
        dlg.showBanner(msg, true);
    }

    function _settleSyncResult(prevStatus) {
        const cur = dlg.actionStatus;
        if (cur === "ok" && prevStatus === "ok") {
            dlg._finishPendingOk();
        } else if (cur === "error" && prevStatus === "error") {
            dlg._finishPendingError(dlg.actionError);
        }
    }

    Timer {
        id: bannerTimer
        interval: 3200
        onTriggered: {
            if (!dlg.statusIsError) dlg.statusBanner = "";
        }
    }

    function showBanner(msg, isErr) {
        dlg.statusBanner = msg;
        dlg.statusIsError = !!isErr;
        if (isErr) bannerTimer.stop();
        else bannerTimer.restart();
    }

    function t(k, fallback) {
        void(dlg.sc3.lang);
        const s = dlg.sc3 && dlg.sc3.tr ? dlg.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }

    function rowSlug(p) {
        if (!p) return "";
        if (p.slug) return String(p.slug);
        if (p.action && p.action !== "undo") return String(p.action);
        return "";
    }

    function formatTime(sec) {
        if (!sec || sec <= 0) return "";
        const d = new Date(sec * 1000);
        const pad = n => String(n).padStart(2, "0");
        return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate())
            + " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
    }

    readonly property real ts: theme.uiTextSize
    readonly property var profiles: (sc3.profiles || []).filter(p => p && p.action !== "undo")
    readonly property var errKeys: Object.keys(sc3.profileErrors || ({}))
    readonly property string slotB: (sc3.config && sc3.config.profiles && sc3.config.profiles.ab_slot_b) || "factory"
    readonly property bool writable: (sc3.writeTier || "off") !== "off"
    readonly property var historyRows: sc3.writeHistory || []
    readonly property bool canUndo: !!sc3.canUndo
    readonly property string undoSummary: String(sc3.undoSummary || "")

    function slotBChoices() {
        const out = ["factory"];
        for (const p of profiles) {
            const sl = rowSlug(p);
            if (sl !== "" && out.indexOf(sl) < 0) out.push(sl);
        }
        return out;
    }
    function nextCloneSlug(baseSlug) {
        const existing = {};
        for (const p of profiles) {
            const sl = rowSlug(p);
            if (sl) existing[sl] = true;
        }
        const root = String(baseSlug || "profile").slice(0, 40);
        let cand = root + "_copy";
        let idx = 2;
        while (existing[cand] && idx < 100) {
            cand = root + "_copy_" + idx;
            idx += 1;
        }
        return cand.slice(0, 48);
    }
    function closeInlinePanels() {
        dlg.diffSlug = "";
        dlg.diffRows = [];
        dlg.importOpen = false;
        dlg.importError = "";
        dlg.renameSlug = "";
        dlg.renameError = "";
        dlg.metaSlug = "";
        dlg.metaError = "";
    }
    function openDiffFor(slug, title) {
        dlg.closeInlinePanels();
        dlg.diffSlug = slug;
        dlg.diffTitle = title;
        dlg.diffRows = (sc3 && sc3.profileDiff) ? (sc3.profileDiff(slug) || []) : [];
    }
    function openRenameFor(slug, title) {
        dlg.closeInlinePanels();
        dlg.renameSlug = slug;
        dlg.renameOldTitle = title;
        dlg.renameNewSlug = slug;
        dlg.renameNewTitle = title;
        dlg.renameError = "";
        Qt.callLater(() => renameSlugBox.forceActiveFocus());
    }
    function openMetaFor(modelData, slug, title, desc) {
        dlg.closeInlinePanels();
        dlg.metaSlug = slug;
        dlg.metaTitle = title;
        const userFallback = dlg.t("profile.user", "пользовательский");
        const rawDesc = modelData.description !== undefined ? String(modelData.description) : desc;
        dlg.metaDesc = rawDesc === userFallback ? "" : rawDesc;
        dlg.metaNotes = Array.isArray(modelData.notes) ? modelData.notes.join("\n") : "";
        dlg.metaError = "";
        Qt.callLater(() => metaTitleBox.forceActiveFocus());
    }
    function submitSaveProfile() {
        if (dlg.actionPending) return;
        const sl = dlg.slugInput.trim();
        const ti = dlg.titleInput.trim() || sl;
        if (!dlg.validSlug(sl)) {
            dlg.slugError = dlg.t("profile.slug", "Имя: a-z, 0-9, -, _");
            return;
        }
        dlg.slugError = "";
        const prev = dlg.actionStatus;
        dlg.pendingActionKind = "save";
        if (dlg.sc3 && dlg.sc3.saveProfile)
            dlg.sc3.saveProfile(sl, ti, dlg.saveTier);
        dlg._settleSyncResult(prev);
    }
    function submitRename() {
        if (dlg.actionPending || !dlg.renameSlug) return;
        const dst = dlg.renameNewSlug.trim();
        const ti = dlg.renameNewTitle.trim();
        if (!dlg.validSlug(dst)) {
            dlg.renameError = dlg.t("profile.slug", "Имя: a-z, 0-9, -, _");
            return;
        }
        dlg.renameError = "";
        const prev = dlg.actionStatus;
        dlg.pendingActionKind = "rename";
        const err = (dlg.sc3 && dlg.sc3.renameProfile) ? dlg.sc3.renameProfile(dlg.renameSlug, dst, ti) : "";
        if (err) {
            dlg.pendingActionKind = "";
            dlg.renameError = err;
            dlg.showBanner(err, true);
        } else {
            dlg._settleSyncResult(prev);
        }
    }
    function submitMeta() {
        if (dlg.actionPending || !dlg.metaSlug) return;
        const ti = dlg.metaTitle.trim();
        if (ti === "") {
            dlg.metaError = dlg.t("profile.title", "Название");
            return;
        }
        const notes = dlg.metaNotes
            .split(/\r?\n/)
            .map(line => line.trim())
            .filter(line => line !== "");
        dlg.metaError = "";
        const prev = dlg.actionStatus;
        dlg.pendingActionKind = "meta";
        const err = (dlg.sc3 && dlg.sc3.updateProfileMeta)
            ? dlg.sc3.updateProfileMeta(dlg.metaSlug, ti, dlg.metaDesc.trim(), notes) : "";
        if (err) {
            dlg.pendingActionKind = "";
            dlg.metaError = err;
            dlg.showBanner(err, true);
        } else {
            dlg._settleSyncResult(prev);
        }
    }
    function cycleSlotB() {
        const list = slotBChoices();
        const idx = list.indexOf(slotB);
        const next = list[(idx + 1) % list.length];
        if (sc3 && sc3.updateConfig)
            sc3.updateConfig({ profiles: { ab_slot_b: next } });
    }
    function validSlug(s) {
        return /^[a-z0-9][a-z0-9_-]{0,47}$/.test(s);
    }

    onVisibleChanged: {
        if (visible) {
            dlg.activeTab = "profiles";
            dlg.statusBanner = "";
            dlg.statusIsError = false;
            if (dlg.sc3 && dlg.sc3.refreshWriteHistory) dlg.sc3.refreshWriteHistory();
            if (dlg.focusSaveProfile) {
                Qt.callLater(() => slugBox.forceActiveFocus());
            }
        } else {
            dlg.deleteConfirmSlug = "";
            dlg.closeInlinePanels();
        }
    }
    onFocusSaveProfileChanged: {
        if (visible && focusSaveProfile) {
            dlg.activeTab = "profiles";
            Qt.callLater(() => slugBox.forceActiveFocus());
        }
    }

    focus: visible
    Keys.onEscapePressed: event => {
        dlg.closeRequested();
        event.accepted = true;
    }

    // Blocking backdrop
    Rectangle {
        anchors.fill: parent
        color: "#aa000000"
        MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            acceptedButtons: Qt.AllButtons
            onClicked: dlg.closeRequested()
            onWheel: wheel => wheel.accepted = true
        }
    }

    Shadow {
        anchors.fill: card
        theme: dlg.theme
        radius: card.radius
        offsetY: 16
        blur: 40
        color: "#b0000000"
    }

    Rectangle {
        id: card
        width: Math.min(780, parent.width - 48)
        height: Math.min(620, parent.height - 48)
        x: Math.round((parent.width - width) / 2)
        y: Math.round(Math.max(20, (parent.height - height) / 2))
        radius: dlg.theme.uiRadius + 4
        color: dlg.theme.menuBg
        border.width: 1
        border.color: dlg.theme.menuBorder

        MouseArea { anchors.fill: parent; onClicked: {} }

        component DlgBtn: Rectangle {
            id: dBtn
            property string text: ""
            property bool primary: false
            property bool danger: false
            property bool enabledBtn: true
            signal clicked()
            implicitWidth: lbl.implicitWidth + 20
            implicitHeight: 28
            radius: dlg.theme.uiRadius === 0 ? 0 : 5
            opacity: enabledBtn ? 1 : 0.4
            color: primary ? Qt.alpha(dlg.theme.accent, dArea.containsMouse && enabledBtn ? 0.28 : 0.16)
                 : danger ? Qt.alpha(dlg.theme.warn, dArea.containsMouse && enabledBtn ? 0.24 : 0.12)
                 : dArea.containsMouse && enabledBtn ? dlg.theme.menuHover : dlg.theme.graphBg
            border.width: 1
            border.color: dBtn.activeFocus && enabledBtn ? dlg.theme.accent
                        : primary ? dlg.theme.accent
                        : danger ? Qt.alpha(dlg.theme.warn, 0.65) : dlg.theme.menuBorder
            activeFocusOnTab: visible && enabledBtn
            Accessible.role: Accessible.Button
            Accessible.name: dBtn.text
            Keys.onReturnPressed: event => {
                if (dBtn.enabledBtn) dBtn.clicked();
                event.accepted = true;
            }
            Keys.onSpacePressed: event => {
                if (dBtn.enabledBtn) dBtn.clicked();
                event.accepted = true;
            }
            Text {
                id: lbl
                anchors.centerIn: parent
                text: dBtn.text
                color: dBtn.primary ? dlg.theme.accent
                     : dBtn.danger ? dlg.theme.warn : dlg.theme.menuText
                font.family: dlg.theme.fontUi
                font.pixelSize: dlg.ts - 1
                font.bold: dBtn.primary
            }
            MouseArea {
                id: dArea
                anchors.fill: parent
                enabled: dBtn.enabledBtn
                hoverEnabled: true
                cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                onClicked: dBtn.clicked()
            }
        }

        component ScrollRail: Rectangle {
            required property Flickable flick
            visible: flick.contentHeight > flick.height + 1
            anchors.right: flick.right
            anchors.top: flick.top
            anchors.bottom: flick.bottom
            anchors.rightMargin: -5
            width: 4
            radius: 2
            color: Qt.alpha(dlg.theme.menuBorder, 0.45)
            Rectangle {
                width: parent.width
                radius: 2
                color: Qt.alpha(dlg.theme.menuDim, 0.75)
                y: Math.max(0, parent.height * flick.visibleArea.yPosition)
                height: Math.max(18, Math.min(parent.height, parent.height * flick.visibleArea.heightRatio))
            }
        }

        // Title bar
        Item {
            id: titleBar
            width: parent.width
            height: 48
            Text {
                x: 20
                anchors.verticalCenter: parent.verticalCenter
                text: dlg.t("profile.manager_title", "Менеджер профилей")
                color: dlg.theme.menuText
                font.family: dlg.theme.fontUi
                font.pixelSize: dlg.ts + 4
                font.bold: true
            }
            Row {
                anchors.right: parent.right
                anchors.rightMargin: 16
                anchors.verticalCenter: parent.verticalCenter
                spacing: 8
                Text {
                    visible: dlg.actionPending || dlg.statusBanner !== ""
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.min(implicitWidth, 280)
                    elide: Text.ElideRight
                    text: dlg.actionPending
                        ? dlg.t("profile.action_pending", "Выполняется…")
                        : dlg.statusBanner
                    color: dlg.actionPending ? dlg.theme.accent
                         : dlg.statusIsError ? dlg.theme.warn : dlg.theme.statusOk
                    font.family: dlg.theme.fontUi
                    font.pixelSize: dlg.ts - 1.5
                }
                DlgBtn {
                    objectName: "openImportTomlBtn"
                    visible: dlg.activeTab === "profiles"
                    primary: dlg.importOpen
                    text: dlg.t("common.import", "Импорт") + " TOML"
                    onClicked: {
                        const next = !dlg.importOpen;
                        dlg.closeInlinePanels();
                        dlg.importOpen = next;
                    }
                }
                DlgBtn {
                    objectName: "closeProfileManagerBtn"
                    implicitWidth: 32
                    text: "×"
                    Accessible.name: dlg.t("common.close", "Закрыть")
                    onClicked: dlg.closeRequested()
                }
            }
            Rectangle {
                anchors.bottom: parent.bottom
                width: parent.width
                height: 1
                color: dlg.theme.menuBorder
            }
        }

        // Tabs bar
        Row {
            id: tabsBar
            x: 20
            y: 56
            spacing: 6
            DlgBtn {
                objectName: "profileTab-profiles"
                primary: dlg.activeTab === "profiles"
                text: dlg.t("profile.tab.list", "Профили")
                onClicked: dlg.activeTab = "profiles"
            }
            DlgBtn {
                objectName: "profileTab-history"
                primary: dlg.activeTab === "history"
                text: dlg.t("profile.tab.history", "История записей")
                    + (dlg.historyRows.length > 0 ? " (" + dlg.historyRows.length + ")" : "")
                onClicked: {
                    dlg.activeTab = "history";
                    if (dlg.sc3 && dlg.sc3.refreshWriteHistory) dlg.sc3.refreshWriteHistory();
                }
            }
        }

        // Tab 1: Profiles
        Column {
            id: profilesTabCol
            visible: dlg.activeTab === "profiles"
            x: 20
            y: 94
            width: parent.width - 40
            height: parent.height - 110
            spacing: 10

            // profileErrors banner
            Rectangle {
                id: errBanner
                visible: dlg.errKeys.length > 0
                width: parent.width
                height: errCol.implicitHeight + 12
                radius: 5
                color: Qt.alpha(dlg.theme.warn, 0.14)
                border.width: 1
                border.color: Qt.alpha(dlg.theme.warn, 0.65)
                Column {
                    id: errCol
                    x: 12; y: 6
                    width: parent.width - 24
                    spacing: 2
                    Text {
                        text: dlg.t("profile.errors_header", "Ошибки загрузки профилей ({count}):")
                            .replace("{count}", dlg.errKeys.length)
                        color: dlg.theme.warn
                        font.family: dlg.theme.fontUi
                        font.pixelSize: dlg.ts - 1
                        font.bold: true
                    }
                    Repeater {
                        model: dlg.errKeys
                        delegate: Text {
                            required property string modelData
                            width: errCol.width
                            elide: Text.ElideRight
                            text: modelData + ": " + String((dlg.sc3.profileErrors || ({}))[modelData] || "")
                            color: dlg.theme.menuText
                            font.family: dlg.theme.fontValue
                            font.pixelSize: dlg.ts - 2
                        }
                    }
                }
            }

            // Inline Diff Panel
            Rectangle {
                id: diffPanel
                objectName: "profileDiffPanel"
                visible: dlg.diffSlug !== ""
                readonly property var changedRows: (dlg.diffRows || []).filter(r => r && !r.same)
                width: parent.width
                height: Math.min(132, 34 + Math.max(1, changedRows.length) * 18)
                radius: 6
                color: dlg.theme.drawerCard
                border.width: 1
                border.color: Qt.alpha(dlg.theme.accent, 0.55)
                clip: true
                Item {
                    id: diffHead
                    width: parent.width
                    height: 28
                    Text {
                        x: 10
                        width: parent.width - 52
                        elide: Text.ElideRight
                        anchors.verticalCenter: parent.verticalCenter
                        text: dlg.t("profile.diff_title", "Сравнение: {name}").replace("{name}", dlg.diffTitle || dlg.diffSlug)
                            + " · "
                            + (diffPanel.changedRows.length === 0
                               ? dlg.t("profile.diff_empty", "Все параметры совпадают")
                               : dlg.t("profile.diff_count", "Отличается {changed} из {total}")
                                   .replace("{changed}", diffPanel.changedRows.length)
                                   .replace("{total}", (dlg.diffRows || []).length))
                        color: dlg.theme.accent
                        font.family: dlg.theme.fontUi
                        font.pixelSize: dlg.ts - 1.5
                        font.bold: true
                    }
                    DlgBtn {
                        anchors.right: parent.right
                        anchors.rightMargin: 6
                        anchors.verticalCenter: parent.verticalCenter
                        implicitWidth: 24
                        implicitHeight: 22
                        text: "×"
                        Accessible.name: dlg.t("common.close", "Закрыть")
                        onClicked: {
                            dlg.diffSlug = "";
                            dlg.diffRows = [];
                        }
                    }
                }
                Flickable {
                    id: diffFlick
                    y: diffHead.height
                    width: parent.width - 8
                    height: parent.height - diffHead.height - 4
                    contentWidth: width
                    contentHeight: diffCol.implicitHeight
                    clip: true
                    Column {
                        id: diffCol
                        x: 10
                        width: parent.width - 20
                        spacing: 2
                        Repeater {
                            model: diffPanel.changedRows
                            delegate: Text {
                                required property var modelData
                                width: diffCol.width
                                elide: Text.ElideRight
                                text: "≠ " + modelData.key + ": " + modelData.now + " → " + modelData.target
                                color: dlg.theme.menuText
                                font.family: dlg.theme.fontValue
                                font.pixelSize: dlg.ts - 2
                            }
                        }
                    }
                }
                ScrollRail { flick: diffFlick }
            }

            // Inline Import TOML Panel
            Rectangle {
                id: importPanel
                objectName: "profileImportPanel"
                visible: dlg.importOpen
                width: parent.width
                height: 148
                radius: 6
                color: dlg.theme.drawerCard
                border.width: 1
                border.color: Qt.alpha(dlg.theme.accent, 0.55)
                Column {
                    x: 10; y: 8
                    width: parent.width - 20
                    spacing: 6
                    Row {
                        width: parent.width
                        spacing: 8
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: dlg.t("profile.import_title", "Импорт профиля (TOML)")
                            color: dlg.theme.menuText
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts - 1
                            font.bold: true
                        }
                        Rectangle {
                            width: 150; height: 24; radius: 4
                            color: dlg.theme.graphBg
                            border.width: 1
                            border.color: impSlugBox.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                            TextInput {
                                id: impSlugBox
                                anchors.fill: parent
                                anchors.leftMargin: 6; anchors.rightMargin: 6
                                verticalAlignment: TextInput.AlignVCenter
                                color: dlg.theme.menuText
                                font.family: dlg.theme.fontValue
                                font.pixelSize: dlg.ts - 2
                                clip: true
                                text: dlg.importSlugHint
                                onTextEdited: {
                                    dlg.importSlugHint = text.toLowerCase();
                                    dlg.importError = "";
                                }
                            }
                            Text {
                                visible: impSlugBox.text === "" && !impSlugBox.activeFocus
                                x: 6; anchors.verticalCenter: parent.verticalCenter
                                text: dlg.t("common.slug_optional", "slug (опционально)")
                                color: dlg.theme.drawerFaint
                                font.family: dlg.theme.fontUi
                                font.pixelSize: dlg.ts - 2.5
                            }
                        }
                        Text {
                            visible: dlg.importError !== ""
                            width: Math.max(40, parent.width - 420)
                            elide: Text.ElideRight
                            anchors.verticalCenter: parent.verticalCenter
                            text: dlg.importError
                            color: dlg.theme.warn
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts - 2
                        }
                        DlgBtn {
                            objectName: "confirmImportTomlBtn"
                            primary: true
                            implicitHeight: 24
                            text: dlg.t("common.import", "Импорт")
                            enabledBtn: dlg.importText.trim() !== ""
                            onClicked: {
                                if (!dlg.sc3 || !dlg.sc3.importProfileToml) return;
                                const err = dlg.sc3.importProfileToml(dlg.importText, dlg.importSlugHint);
                                if (err) {
                                    dlg.importError = err;
                                } else {
                                    dlg.importText = "";
                                    dlg.importSlugHint = "";
                                    dlg.importError = "";
                                    dlg.importOpen = false;
                                    dlg.showBanner(dlg.t("profile.import_ok", "Профиль импортирован"), false);
                                }
                            }
                        }
                    }
                    Rectangle {
                        width: parent.width
                        height: 98
                        radius: 4
                        color: dlg.theme.graphBg
                        border.width: 1
                        border.color: impEdit.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                        clip: true
                        Flickable {
                            id: impFlick
                            anchors.fill: parent
                            anchors.margins: 6
                            contentWidth: width
                            contentHeight: Math.max(height, impEdit.paintedHeight)
                            clip: true
                            TextEdit {
                                id: impEdit
                                objectName: "importTomlEdit"
                                width: parent.width
                                color: dlg.theme.menuText
                                font.family: dlg.theme.fontValue
                                font.pixelSize: dlg.ts - 2
                                wrapMode: TextEdit.WrapAnywhere
                                text: dlg.importText
                                onTextChanged: {
                                    if (dlg.importText !== text) {
                                        dlg.importText = text;
                                        dlg.importError = "";
                                    }
                                }
                            }
                            Text {
                                visible: impEdit.text === "" && !impEdit.activeFocus
                                text: dlg.t("profile.import_placeholder", "Вставьте TOML профиля…")
                                color: dlg.theme.drawerFaint
                                font.family: dlg.theme.fontUi
                                font.pixelSize: dlg.ts - 2
                            }
                        }
                        ScrollRail { flick: impFlick }
                    }
                }
            }

            // Inline Rename Panel
            Rectangle {
                id: renamePanel
                objectName: "profileRenamePanel"
                visible: dlg.renameSlug !== ""
                width: parent.width
                height: 76
                radius: 6
                color: dlg.theme.drawerCard
                border.width: 1
                border.color: Qt.alpha(dlg.theme.accent, 0.55)
                Column {
                    x: 10; y: 8
                    width: parent.width - 20
                    spacing: 6
                    Row {
                        width: parent.width
                        spacing: 8
                        Text {
                            text: dlg.t("profile.rename_title", "Переименование: {name}").replace("{name}", dlg.renameSlug)
                            color: dlg.theme.accent
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts - 1
                            font.bold: true
                        }
                        Text {
                            visible: dlg.renameError !== ""
                            text: dlg.renameError
                            color: dlg.theme.warn
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts - 1.5
                        }
                    }
                    Row {
                        width: parent.width
                        spacing: 8
                        Rectangle {
                            width: 190; height: 28; radius: 4
                            color: dlg.theme.graphBg
                            border.width: 1
                            border.color: renameSlugBox.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                            TextInput {
                                id: renameSlugBox
                                objectName: "renameProfileSlug"
                                anchors.fill: parent
                                anchors.leftMargin: 8; anchors.rightMargin: 8
                                verticalAlignment: TextInput.AlignVCenter
                                color: dlg.theme.menuText
                                font.family: dlg.theme.fontValue
                                font.pixelSize: dlg.ts - 1
                                clip: true
                                text: dlg.renameNewSlug
                                onTextEdited: {
                                    dlg.renameNewSlug = text.toLowerCase();
                                    dlg.renameError = "";
                                }
                                onAccepted: dlg.submitRename()
                            }
                        }
                        Rectangle {
                            width: Math.max(120, parent.width - 190 - renameSaveBtn.width - renameCancelBtn.width - 24)
                            height: 28; radius: 4
                            color: dlg.theme.graphBg
                            border.width: 1
                            border.color: renameTitleBox.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                            TextInput {
                                id: renameTitleBox
                                objectName: "renameProfileTitle"
                                anchors.fill: parent
                                anchors.leftMargin: 8; anchors.rightMargin: 8
                                verticalAlignment: TextInput.AlignVCenter
                                color: dlg.theme.menuText
                                font.family: dlg.theme.fontUi
                                font.pixelSize: dlg.ts - 1
                                clip: true
                                text: dlg.renameNewTitle
                                onTextEdited: dlg.renameNewTitle = text
                                onAccepted: dlg.submitRename()
                            }
                        }
                        DlgBtn {
                            id: renameSaveBtn
                            objectName: "confirmRenameProfileBtn"
                            primary: true
                            text: dlg.t("common.save", "Сохранить")
                            enabledBtn: !dlg.actionPending && dlg.renameNewSlug.trim() !== ""
                            onClicked: dlg.submitRename()
                        }
                        DlgBtn {
                            id: renameCancelBtn
                            text: dlg.t("common.cancel", "Отмена")
                            onClicked: {
                                dlg.renameSlug = "";
                                dlg.renameError = "";
                            }
                        }
                    }
                }
            }

            // Inline Metadata Edit Panel
            Rectangle {
                id: metaPanel
                objectName: "profileMetaPanel"
                visible: dlg.metaSlug !== ""
                width: parent.width
                height: 152
                radius: 6
                color: dlg.theme.drawerCard
                border.width: 1
                border.color: Qt.alpha(dlg.theme.accent, 0.55)
                Column {
                    x: 10; y: 8
                    width: parent.width - 20
                    spacing: 6
                    Row {
                        width: parent.width
                        spacing: 8
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: dlg.t("profile.meta_title", "Метаданные: {name}").replace("{name}", dlg.metaSlug)
                            color: dlg.theme.accent
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts - 1
                            font.bold: true
                        }
                        Text {
                            visible: dlg.metaError !== ""
                            anchors.verticalCenter: parent.verticalCenter
                            text: dlg.metaError
                            color: dlg.theme.warn
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts - 1.5
                        }
                    }
                    Row {
                        width: parent.width
                        spacing: 8
                        Rectangle {
                            width: Math.floor((parent.width - 8) * 0.4); height: 28; radius: 4
                            color: dlg.theme.graphBg
                            border.width: 1
                            border.color: metaTitleBox.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                            TextInput {
                                id: metaTitleBox
                                objectName: "metaProfileTitle"
                                anchors.fill: parent
                                anchors.leftMargin: 8; anchors.rightMargin: 8
                                verticalAlignment: TextInput.AlignVCenter
                                color: dlg.theme.menuText
                                font.family: dlg.theme.fontUi
                                font.pixelSize: dlg.ts - 1
                                clip: true
                                text: dlg.metaTitle
                                onTextEdited: { dlg.metaTitle = text; dlg.metaError = ""; }
                                onAccepted: dlg.submitMeta()
                            }
                            Text {
                                visible: metaTitleBox.text === "" && !metaTitleBox.activeFocus
                                x: 8; anchors.verticalCenter: parent.verticalCenter
                                text: dlg.t("profile.title", "Название")
                                color: dlg.theme.drawerFaint
                                font.family: dlg.theme.fontUi; font.pixelSize: dlg.ts - 2
                            }
                        }
                        Rectangle {
                            width: Math.floor((parent.width - 8) * 0.6); height: 28; radius: 4
                            color: dlg.theme.graphBg
                            border.width: 1
                            border.color: metaDescBox.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                            TextInput {
                                id: metaDescBox
                                objectName: "metaProfileDesc"
                                anchors.fill: parent
                                anchors.leftMargin: 8; anchors.rightMargin: 8
                                verticalAlignment: TextInput.AlignVCenter
                                color: dlg.theme.menuText
                                font.family: dlg.theme.fontUi
                                font.pixelSize: dlg.ts - 1
                                clip: true
                                text: dlg.metaDesc
                                onTextEdited: dlg.metaDesc = text
                                onAccepted: dlg.submitMeta()
                            }
                            Text {
                                visible: metaDescBox.text === "" && !metaDescBox.activeFocus
                                x: 8; anchors.verticalCenter: parent.verticalCenter
                                text: dlg.t("profile.description", "Описание")
                                color: dlg.theme.drawerFaint
                                font.family: dlg.theme.fontUi; font.pixelSize: dlg.ts - 2
                            }
                        }
                    }
                    Row {
                        width: parent.width
                        spacing: 8
                        Rectangle {
                            width: Math.max(180, parent.width - metaSaveBtn.width - metaCancelBtn.width - 16)
                            height: 68; radius: 4
                            color: dlg.theme.graphBg
                            border.width: 1
                            border.color: metaNotesEdit.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                            clip: true
                            Flickable {
                                id: metaNotesFlick
                                anchors.fill: parent
                                anchors.margins: 6
                                contentWidth: width
                                contentHeight: Math.max(height, metaNotesEdit.paintedHeight)
                                clip: true
                                TextEdit {
                                    id: metaNotesEdit
                                    objectName: "metaProfileNotes"
                                    width: parent.width
                                    color: dlg.theme.menuText
                                    font.family: dlg.theme.fontUi
                                    font.pixelSize: dlg.ts - 1.5
                                    wrapMode: TextEdit.Wrap
                                    text: dlg.metaNotes
                                    onTextChanged: if (dlg.metaNotes !== text) dlg.metaNotes = text
                                }
                                Text {
                                    visible: metaNotesEdit.text === "" && !metaNotesEdit.activeFocus
                                    text: dlg.t("profile.notes", "Заметки (по строке)")
                                    color: dlg.theme.drawerFaint
                                    font.family: dlg.theme.fontUi; font.pixelSize: dlg.ts - 2
                                }
                            }
                            ScrollRail { flick: metaNotesFlick }
                        }
                        Column {
                            spacing: 6
                            anchors.verticalCenter: parent.verticalCenter
                            DlgBtn {
                                id: metaSaveBtn
                                objectName: "confirmMetaProfileBtn"
                                primary: true
                                text: dlg.t("common.save", "Сохранить")
                                enabledBtn: !dlg.actionPending && dlg.metaTitle.trim() !== ""
                                onClicked: dlg.submitMeta()
                            }
                            DlgBtn {
                                id: metaCancelBtn
                                text: dlg.t("common.cancel", "Отмена")
                                onClicked: {
                                    dlg.metaSlug = "";
                                    dlg.metaError = "";
                                }
                            }
                        }
                    }
                }
            }

            // Profile list
            Rectangle {
                width: parent.width
                height: Math.max(120, parent.height
                    - (errBanner.visible ? errBanner.height + 10 : 0)
                    - (diffPanel.visible ? diffPanel.height + 10 : 0)
                    - (importPanel.visible ? importPanel.height + 10 : 0)
                    - (renamePanel.visible ? renamePanel.height + 10 : 0)
                    - (metaPanel.visible ? metaPanel.height + 10 : 0)
                    - saveCard.height - bottomRow.height - 20)
                radius: 6
                color: dlg.theme.graphBg
                border.width: 1
                border.color: dlg.theme.menuBorder
                clip: true

                Flickable {
                    id: listFlick
                    anchors.fill: parent
                    anchors.margins: 8
                    anchors.rightMargin: 12
                    contentWidth: width
                    contentHeight: pList.implicitHeight
                    clip: true

                    Column {
                        id: pList
                        width: parent.width
                        spacing: 6

                        Text {
                            visible: dlg.profiles.length === 0
                            text: dlg.t("profile.empty", "Профилей пока нет")
                            color: dlg.theme.menuDim
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts
                            padding: 12
                        }

                        Repeater {
                            model: dlg.profiles
                            delegate: Rectangle {
                                id: pRow
                                required property var modelData
                                readonly property string slug: dlg.rowSlug(modelData)
                                readonly property string title: modelData.title || modelData.name || slug
                                readonly property string desc: modelData.description || modelData.note || ""
                                readonly property string reqTier: modelData.tier || "dsp_safe"
                                readonly property bool isBuiltin: !!modelData.builtin
                                readonly property bool active: modelData.active !== undefined ? modelData.active
                                                              : (title === dlg.sc3.profile || (slug !== "" && slug === dlg.sc3.profile))
                                readonly property bool rowEnabled: modelData.enabled !== false
                                readonly property bool confirmingDelete: dlg.deleteConfirmSlug !== "" && dlg.deleteConfirmSlug === pRow.slug
                                width: pList.width
                                height: confirmingDelete ? 110 : 76
                                radius: 5
                                color: active ? Qt.alpha(dlg.theme.accent, 0.1) : dlg.theme.drawerCard
                                border.width: 1
                                border.color: active ? dlg.theme.accent : dlg.theme.drawerCardEdge

                                Column {
                                    x: 12
                                    y: 8
                                    width: parent.width - 24
                                    spacing: 6

                                    Item {
                                        width: parent.width
                                        height: 30
                                        Column {
                                            width: Math.max(120, parent.width - topActions.width - 12)
                                            anchors.verticalCenter: parent.verticalCenter
                                            spacing: 1
                                            Row {
                                                spacing: 6
                                                Text {
                                                    text: pRow.title
                                                    color: dlg.theme.menuText
                                                    font.family: dlg.theme.fontUi
                                                    font.pixelSize: dlg.ts + 0.5
                                                    font.bold: true
                                                }
                                                Rectangle {
                                                    height: 17
                                                    width: bLbl.implicitWidth + 10
                                                    radius: 8.5
                                                    color: pRow.isBuiltin ? dlg.theme.headerChip : Qt.alpha(dlg.theme.accent, 0.14)
                                                    border.width: 1
                                                    border.color: pRow.isBuiltin ? dlg.theme.menuBorder : Qt.alpha(dlg.theme.accent, 0.45)
                                                    Text {
                                                        id: bLbl
                                                        anchors.centerIn: parent
                                                        text: pRow.isBuiltin ? dlg.t("profile.builtin", "встроенный")
                                                                             : dlg.t("profile.user", "пользовательский")
                                                        color: pRow.isBuiltin ? dlg.theme.menuDim : dlg.theme.accent
                                                        font.family: dlg.theme.fontUi
                                                        font.pixelSize: 10
                                                    }
                                                }
                                                Rectangle {
                                                    visible: pRow.reqTier === "dsp_full"
                                                    height: 17
                                                    width: tLbl.implicitWidth + 8
                                                    radius: 8.5
                                                    color: Qt.alpha(dlg.theme.warn, 0.14)
                                                    border.width: 1
                                                    border.color: Qt.alpha(dlg.theme.warn, 0.5)
                                                    Text {
                                                        id: tLbl
                                                        anchors.centerIn: parent
                                                        text: "dsp_full"
                                                        color: dlg.theme.warn
                                                        font.family: dlg.theme.fontValue
                                                        font.pixelSize: 10
                                                    }
                                                }
                                                Text {
                                                    visible: pRow.slug !== ""
                                                    text: pRow.slug
                                                    color: dlg.theme.drawerFaint
                                                    font.family: dlg.theme.fontValue
                                                    font.pixelSize: dlg.ts - 2
                                                    anchors.verticalCenter: parent.verticalCenter
                                                }
                                            }
                                            Text {
                                                width: parent.width
                                                elide: Text.ElideRight
                                                text: !pRow.rowEnabled && pRow.reqTier === "dsp_full" && dlg.writable && dlg.sc3.connected && !dlg.sc3.frozen
                                                    ? dlg.t("tier.blocked", "Требуется уровень «{tier}»").replace("{tier}", "dsp_full")
                                                    : pRow.desc
                                                color: !pRow.rowEnabled && pRow.reqTier === "dsp_full" && dlg.writable
                                                    ? dlg.theme.warn : dlg.theme.menuDim
                                                font.family: dlg.theme.fontUi
                                                font.pixelSize: dlg.ts - 2
                                            }
                                        }
                                        Row {
                                            id: topActions
                                            anchors.right: parent.right
                                            anchors.verticalCenter: parent.verticalCenter
                                            spacing: 5
                                            DlgBtn {
                                                text: dlg.t("profile.apply", "Применить")
                                                primary: true
                                                enabledBtn: pRow.rowEnabled && dlg.sc3.connected && !dlg.sc3.frozen && dlg.writable
                                                            && (pRow.slug !== "" || !!pRow.modelData.action)
                                                onClicked: {
                                                    if (pRow.slug !== "" && dlg.sc3.applyProfile)
                                                        dlg.sc3.applyProfile(pRow.slug);
                                                    else if (pRow.modelData.action && dlg.sc3.profileAction)
                                                        dlg.sc3.profileAction(pRow.modelData.action);
                                                }
                                            }
                                            DlgBtn {
                                                objectName: "profileDeleteBtn-" + pRow.slug
                                                visible: !pRow.isBuiltin && pRow.slug !== "" && !pRow.confirmingDelete
                                                text: dlg.t("common.delete", "Удалить")
                                                danger: true
                                                enabledBtn: !dlg.actionPending
                                                onClicked: dlg.deleteConfirmSlug = pRow.slug
                                            }
                                        }
                                    }

                                    Row {
                                        anchors.right: parent.right
                                        spacing: 5
                                        DlgBtn {
                                            objectName: "profileDiffBtn-" + pRow.slug
                                            visible: pRow.slug !== ""
                                            implicitHeight: 24
                                            text: dlg.t("profile.diff", "Сравнить")
                                            onClicked: dlg.openDiffFor(pRow.slug, pRow.title)
                                        }
                                        DlgBtn {
                                            objectName: "profileCloneBtn-" + pRow.slug
                                            visible: pRow.slug !== ""
                                            implicitHeight: 24
                                            text: dlg.t("common.clone", "Дублировать")
                                            enabledBtn: !dlg.actionPending
                                            onClicked: {
                                                if (!dlg.sc3 || !dlg.sc3.duplicateProfile) return;
                                                const copySlug = dlg.nextCloneSlug(pRow.slug);
                                                const prev = dlg.actionStatus;
                                                dlg.pendingActionKind = "clone";
                                                dlg.sc3.duplicateProfile(
                                                    pRow.slug,
                                                    copySlug,
                                                    pRow.title + dlg.t("profile.copy_suffix", " (копия)")
                                                );
                                                dlg._settleSyncResult(prev);
                                            }
                                        }
                                        DlgBtn {
                                            objectName: "profileExportBtn-" + pRow.slug
                                            visible: pRow.slug !== ""
                                            implicitHeight: 24
                                            text: "TOML"
                                            onClicked: {
                                                if (!dlg.sc3 || !dlg.sc3.exportProfileToml) return;
                                                const txt = dlg.sc3.exportProfileToml(pRow.slug);
                                                if (txt && dlg.sc3.copyText) {
                                                    dlg.sc3.copyText(txt);
                                                    dlg.showBanner(dlg.t("profile.export_copied", "TOML скопирован в буфер"), false);
                                                }
                                            }
                                        }
                                        DlgBtn {
                                            objectName: "profileRenameBtn-" + pRow.slug
                                            visible: !pRow.isBuiltin && pRow.slug !== ""
                                            implicitHeight: 24
                                            text: dlg.t("profile.rename", "Переименовать")
                                            enabledBtn: !dlg.actionPending
                                            onClicked: dlg.openRenameFor(pRow.slug, pRow.title)
                                        }
                                        DlgBtn {
                                            objectName: "profileMetaBtn-" + pRow.slug
                                            visible: !pRow.isBuiltin && pRow.slug !== ""
                                            implicitHeight: 24
                                            text: dlg.t("profile.meta_edit", "Описание")
                                            enabledBtn: !dlg.actionPending
                                            onClicked: dlg.openMetaFor(pRow.modelData, pRow.slug, pRow.title, pRow.desc)
                                        }
                                    }

                                    // 2-step delete confirmation bar
                                    Row {
                                        visible: pRow.confirmingDelete
                                        anchors.right: parent.right
                                        spacing: 8
                                        Text {
                                            anchors.verticalCenter: parent.verticalCenter
                                            text: dlg.t("profile.delete_confirm", "Удалить профиль «{name}»?")
                                                .replace("{name}", pRow.title)
                                            color: dlg.theme.warn
                                            font.family: dlg.theme.fontUi
                                            font.pixelSize: dlg.ts - 1.5
                                            font.bold: true
                                        }
                                        DlgBtn {
                                            objectName: "profileDeleteConfirmBtn-" + pRow.slug
                                            implicitHeight: 24
                                            danger: true
                                            text: dlg.t("common.delete", "Удалить")
                                            enabledBtn: !dlg.actionPending
                                            onClicked: {
                                                if (!dlg.sc3 || !dlg.sc3.deleteProfile) return;
                                                const prev = dlg.actionStatus;
                                                dlg.pendingActionKind = "delete";
                                                dlg.sc3.deleteProfile(pRow.slug);
                                                dlg._settleSyncResult(prev);
                                            }
                                        }
                                        DlgBtn {
                                            implicitHeight: 24
                                            text: dlg.t("common.cancel", "Отмена")
                                            onClicked: dlg.deleteConfirmSlug = ""
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                ScrollRail { flick: listFlick }
            }

            // Save new profile form
            Rectangle {
                id: saveCard
                width: parent.width
                height: 82
                radius: 6
                color: dlg.theme.drawerCard
                border.width: 1
                border.color: dlg.theme.drawerCardEdge

                Column {
                    x: 12; y: 10
                    width: parent.width - 24
                    spacing: 6
                    Row {
                        width: parent.width
                        spacing: 10
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: dlg.t("profile.save_as", "Сохранить как…")
                            color: dlg.theme.menuText
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts - 0.5
                            font.bold: true
                        }
                        Text {
                            visible: dlg.slugError !== ""
                            anchors.verticalCenter: parent.verticalCenter
                            width: Math.max(40, parent.width - 150)
                            elide: Text.ElideRight
                            text: dlg.slugError
                            color: dlg.theme.warn
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts - 1.5
                        }
                    }
                    Row {
                        width: parent.width
                        spacing: 6
                        Rectangle {
                            width: 158; height: 30; radius: 4
                            color: dlg.theme.graphBg
                            border.width: 1
                            border.color: slugBox.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                            TextInput {
                                id: slugBox
                                objectName: "newProfileSlug"
                                anchors.fill: parent
                                anchors.leftMargin: 8; anchors.rightMargin: 8
                                verticalAlignment: TextInput.AlignVCenter
                                color: dlg.theme.menuText
                                font.family: dlg.theme.fontValue
                                font.pixelSize: dlg.ts - 1
                                clip: true
                                text: dlg.slugInput
                                onTextEdited: {
                                    dlg.slugInput = text.toLowerCase();
                                    dlg.slugError = "";
                                }
                                onAccepted: dlg.submitSaveProfile()
                            }
                            Text {
                                visible: slugBox.text === "" && !slugBox.activeFocus
                                x: 8; anchors.verticalCenter: parent.verticalCenter
                                text: "slug (a-z, 0-9, -, _)"
                                color: dlg.theme.drawerFaint
                                font.family: dlg.theme.fontUi
                                font.pixelSize: dlg.ts - 2
                            }
                        }
                        Rectangle {
                            width: Math.max(100, parent.width - 158 - tierRow.width - saveNewBtn.width - 18)
                            height: 30; radius: 4
                            color: dlg.theme.graphBg
                            border.width: 1
                            border.color: titleBox.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                            TextInput {
                                id: titleBox
                                objectName: "newProfileTitle"
                                anchors.fill: parent
                                anchors.leftMargin: 8; anchors.rightMargin: 8
                                verticalAlignment: TextInput.AlignVCenter
                                color: dlg.theme.menuText
                                font.family: dlg.theme.fontUi
                                font.pixelSize: dlg.ts - 1
                                clip: true
                                text: dlg.titleInput
                                onTextEdited: dlg.titleInput = text
                                onAccepted: dlg.submitSaveProfile()
                            }
                            Text {
                                visible: titleBox.text === "" && !titleBox.activeFocus
                                x: 8; anchors.verticalCenter: parent.verticalCenter
                                text: dlg.t("profile.title", "Название")
                                color: dlg.theme.drawerFaint
                                font.family: dlg.theme.fontUi
                                font.pixelSize: dlg.ts - 2
                            }
                        }
                        Row {
                            id: tierRow
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 3
                            DlgBtn {
                                objectName: "saveTierBtn-dsp_safe"
                                implicitHeight: 30
                                primary: dlg.saveTier === "dsp_safe"
                                text: "dsp_safe"
                                onClicked: dlg.saveTier = "dsp_safe"
                            }
                            DlgBtn {
                                objectName: "saveTierBtn-dsp_full"
                                implicitHeight: 30
                                primary: dlg.saveTier === "dsp_full"
                                text: "dsp_full"
                                onClicked: dlg.saveTier = "dsp_full"
                            }
                        }
                        DlgBtn {
                            id: saveNewBtn
                            objectName: "saveProfileBtn"
                            implicitHeight: 30
                            primary: true
                            text: dlg.t("common.save", "Сохранить")
                            enabledBtn: !dlg.actionPending && dlg.slugInput.trim() !== ""
                            onClicked: dlg.submitSaveProfile()
                        }
                    }
                }
            }

            // Bottom row: capture factory + A/B slot B selector
            Item {
                id: bottomRow
                width: parent.width
                height: 32

                Row {
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 10
                    DlgBtn {
                        objectName: "captureFactoryBtn"
                        text: dlg.t("common.capture_factory", "Снять заводской снимок")
                        enabledBtn: dlg.sc3.connected && !dlg.sc3.frozen
                        onClicked: {
                            if (dlg.sc3 && dlg.sc3.captureFactory)
                                dlg.sc3.captureFactory();
                        }
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: dlg.sc3.factoryAvailable
                              ? dlg.t("profile.factory_ready", "заводской эталон сохранён")
                              : dlg.t("profile.factory_missing", "Заводской снимок ещё не сохранён")
                        color: dlg.sc3.factoryAvailable ? dlg.theme.statusOk : dlg.theme.menuDim
                        font.family: dlg.theme.fontUi
                        font.pixelSize: dlg.ts - 1.5
                    }
                }

                Row {
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 8
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: dlg.t("settings.daemon.ab_slot_b", "Слот B (A/B)") + ":"
                        color: dlg.theme.menuDim
                        font.family: dlg.theme.fontUi
                        font.pixelSize: dlg.ts - 1.5
                    }
                    DlgBtn {
                        text: dlg.slotB
                        onClicked: dlg.cycleSlotB()
                    }
                }
            }
        }

        // Tab 2: Write History / Undo
        Column {
            visible: dlg.activeTab === "history"
            x: 20
            y: 94
            width: parent.width - 40
            height: parent.height - 110
            spacing: 10

            Rectangle {
                width: parent.width
                height: 48
                radius: 6
                color: dlg.theme.drawerCard
                border.width: 1
                border.color: dlg.canUndo ? Qt.alpha(dlg.theme.accent, 0.55) : dlg.theme.drawerCardEdge

                Text {
                    x: 12
                    width: Math.max(120, parent.width - histBtns.width - 36)
                    elide: Text.ElideRight
                    anchors.verticalCenter: parent.verticalCenter
                    text: dlg.canUndo
                        ? dlg.t("profile.history.undo_ready", "Доступен откат: {summary}")
                            .replace("{summary}", dlg.undoSummary || "—")
                        : dlg.t("profile.history.undo_none", "Нет сеансов для отката")
                    color: dlg.canUndo ? dlg.theme.accent : dlg.theme.menuDim
                    font.family: dlg.theme.fontUi
                    font.pixelSize: dlg.ts - 0.5
                    font.bold: dlg.canUndo
                }

                Row {
                    id: histBtns
                    anchors.right: parent.right
                    anchors.rightMargin: 10
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 6
                    DlgBtn {
                        objectName: "refreshHistoryBtn"
                        text: dlg.t("common.refresh", "Обновить")
                        onClicked: {
                            if (dlg.sc3 && dlg.sc3.refreshWriteHistory) dlg.sc3.refreshWriteHistory();
                        }
                    }
                    DlgBtn {
                        objectName: "historyUndoBtn"
                        primary: true
                        text: dlg.t("profile.undo", "Вернуть как было")
                        enabledBtn: dlg.canUndo && dlg.sc3.connected && !dlg.sc3.frozen && dlg.writable
                        onClicked: {
                            if (dlg.sc3 && dlg.sc3.applyProfile) dlg.sc3.applyProfile("undo");
                        }
                    }
                }
            }

            Rectangle {
                width: parent.width
                height: Math.max(120, parent.height - 58)
                radius: 6
                color: dlg.theme.graphBg
                border.width: 1
                border.color: dlg.theme.menuBorder
                clip: true

                Flickable {
                    id: histFlick
                    anchors.fill: parent
                    anchors.margins: 8
                    anchors.rightMargin: 12
                    contentWidth: width
                    contentHeight: histCol.implicitHeight
                    clip: true

                    Column {
                        id: histCol
                        width: parent.width
                        spacing: 6

                        Text {
                            visible: dlg.historyRows.length === 0
                            text: dlg.t("profile.history.empty", "Журнал записей пуст")
                            color: dlg.theme.menuDim
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts
                            padding: 12
                        }

                        Repeater {
                            model: dlg.historyRows
                            delegate: Rectangle {
                                required property var modelData
                                readonly property string sid: String(modelData.session || "")
                                readonly property string what: String(modelData.what || "?")
                                readonly property int writesN: Number(modelData.writes || 0)
                                readonly property int countN: Number(modelData.count !== undefined ? modelData.count : writesN)
                                readonly property int rollbacksN: Number(modelData.rollbacks || 0)
                                readonly property bool ended: !!modelData.ended
                                readonly property bool isUndo: !!modelData.undoes
                                readonly property string tsText: dlg.formatTime(Number(modelData.time || 0))
                                width: histCol.width
                                height: 52
                                radius: 5
                                color: dlg.theme.drawerCard
                                border.width: 1
                                border.color: isUndo ? Qt.alpha(dlg.theme.accent, 0.4) : dlg.theme.drawerCardEdge

                                Column {
                                    x: 12
                                    width: parent.width - 24
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 3
                                    Item {
                                        width: parent.width
                                        height: 18
                                        Row {
                                            spacing: 6
                                            anchors.verticalCenter: parent.verticalCenter
                                            Text {
                                                text: what
                                                color: dlg.theme.menuText
                                                font.family: dlg.theme.fontUi
                                                font.pixelSize: dlg.ts - 0.5
                                                font.bold: true
                                            }
                                            Rectangle {
                                                visible: isUndo
                                                height: 16
                                                width: uLbl.implicitWidth + 8
                                                radius: 8
                                                color: Qt.alpha(dlg.theme.accent, 0.16)
                                                border.width: 1
                                                border.color: Qt.alpha(dlg.theme.accent, 0.5)
                                                Text {
                                                    id: uLbl
                                                    anchors.centerIn: parent
                                                    text: dlg.t("profile.history.session_undo", "откат")
                                                    color: dlg.theme.accent
                                                    font.family: dlg.theme.fontUi
                                                    font.pixelSize: 10
                                                }
                                            }
                                            Text {
                                                text: sid.slice(0, 12)
                                                color: dlg.theme.drawerFaint
                                                font.family: dlg.theme.fontValue
                                                font.pixelSize: dlg.ts - 2
                                                anchors.verticalCenter: parent.verticalCenter
                                            }
                                        }
                                        Text {
                                            anchors.right: parent.right
                                            anchors.verticalCenter: parent.verticalCenter
                                            text: tsText
                                            color: dlg.theme.drawerFaint
                                            font.family: dlg.theme.fontValue
                                            font.pixelSize: dlg.ts - 2
                                        }
                                    }
                                    Row {
                                        spacing: 12
                                        Text {
                                            text: dlg.t("profile.history.writes", "записей: {writes} (парам.: {count})")
                                                .replace("{writes}", writesN)
                                                .replace("{count}", countN)
                                            color: dlg.theme.menuDim
                                            font.family: dlg.theme.fontValue
                                            font.pixelSize: dlg.ts - 2
                                        }
                                        Text {
                                            visible: rollbacksN > 0
                                            text: dlg.t("profile.history.rollbacks", "откатов: {n}")
                                                .replace("{n}", rollbacksN)
                                            color: dlg.theme.warn
                                            font.family: dlg.theme.fontValue
                                            font.pixelSize: dlg.ts - 2
                                        }
                                        Text {
                                            text: ended
                                                ? dlg.t("profile.history.ended", "завершён")
                                                : dlg.t("profile.history.open", "не завершён")
                                            color: ended ? dlg.theme.statusOk : dlg.theme.warn
                                            font.family: dlg.theme.fontUi
                                            font.pixelSize: dlg.ts - 2
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                ScrollRail { flick: histFlick }
            }
        }
    }
}
