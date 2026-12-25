import QtQuick

// Modal Profile Manager dialog inside Sc3Window:
//   - profileErrors warning banner
//   - profile list with built-in badge, Apply, Delete (user profiles only)
//   - Save new profile form (slug + title)
//   - Capture factory snapshot + A/B slot B selector
Item {
    id: dlg
    required property Tokens theme
    required property QtObject sc3
    signal closeRequested()

    property string slugInput: ""
    property string titleInput: ""
    property string slugError: ""
    property string diffSlug: ""
    property string diffTitle: ""
    property var diffRows: []
    property bool importOpen: false
    property string importText: ""
    property string importSlugHint: ""
    property string importError: ""
    property string statusBanner: ""

    Timer {
        id: bannerTimer
        interval: 2600
        onTriggered: dlg.statusBanner = ""
    }

    function showBanner(msg) {
        dlg.statusBanner = msg;
        bannerTimer.restart();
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

    readonly property real ts: theme.uiTextSize
    readonly property var profiles: (sc3.profiles || []).filter(p => p && p.action !== "undo")
    readonly property var errKeys: Object.keys(sc3.profileErrors || ({}))
    readonly property string slotB: (sc3.config && sc3.config.profiles && sc3.config.profiles.ab_slot_b) || "factory"
    readonly property bool writable: (sc3.writeTier || "off") !== "off"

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
    function openDiffFor(slug, title) {
        dlg.importOpen = false;
        dlg.importError = "";
        dlg.diffSlug = slug;
        dlg.diffTitle = title;
        dlg.diffRows = (sc3 && sc3.profileDiff) ? (sc3.profileDiff(slug) || []) : [];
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
        width: Math.min(720, parent.width - 64)
        height: Math.min(580, parent.height - 64)
        x: Math.round((parent.width - width) / 2)
        y: Math.round(Math.max(24, (parent.height - height) / 2))
        radius: dlg.theme.uiRadius + 4
        color: dlg.theme.menuBg
        border.width: 1
        border.color: dlg.theme.menuBorder

        // Absorb clicks inside the dialog card
        MouseArea { anchors.fill: parent; onClicked: {} }

        component DlgBtn: Rectangle {
            property string text: ""
            property bool primary: false
            property bool danger: false
            property bool enabledBtn: true
            signal clicked()
            implicitWidth: lbl.implicitWidth + 20
            implicitHeight: 30
            radius: dlg.theme.uiRadius === 0 ? 0 : 5
            opacity: enabledBtn ? 1 : 0.4
            color: primary ? Qt.alpha(dlg.theme.accent, dArea.containsMouse && enabledBtn ? 0.28 : 0.16)
                 : danger ? Qt.alpha(dlg.theme.warn, dArea.containsMouse && enabledBtn ? 0.24 : 0.12)
                 : dArea.containsMouse && enabledBtn ? dlg.theme.menuHover : dlg.theme.graphBg
            border.width: 1
            border.color: primary ? dlg.theme.accent
                        : danger ? Qt.alpha(dlg.theme.warn, 0.65) : dlg.theme.menuBorder
            Text {
                id: lbl
                anchors.centerIn: parent
                text: parent.text
                color: parent.primary ? dlg.theme.accent
                     : parent.danger ? dlg.theme.warn : dlg.theme.menuText
                font.family: dlg.theme.fontUi
                font.pixelSize: dlg.ts - 1
                font.bold: parent.primary
            }
            MouseArea {
                id: dArea
                anchors.fill: parent
                enabled: parent.enabledBtn
                hoverEnabled: true
                cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                onClicked: parent.clicked()
            }
        }

        // Title bar
        Item {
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
                    visible: dlg.statusBanner !== ""
                    anchors.verticalCenter: parent.verticalCenter
                    text: dlg.statusBanner
                    color: dlg.theme.statusOk
                    font.family: dlg.theme.fontUi
                    font.pixelSize: dlg.ts - 1.5
                }
                DlgBtn {
                    objectName: "openImportTomlBtn"
                    primary: dlg.importOpen
                    text: dlg.t("common.import", "Импорт") + " TOML"
                    onClicked: {
                        dlg.diffSlug = "";
                        dlg.diffRows = [];
                        dlg.importError = "";
                        dlg.importOpen = !dlg.importOpen;
                    }
                }
                DlgBtn {
                    objectName: "closeProfileManagerBtn"
                    implicitWidth: 32
                    text: "×"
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

        Column {
            x: 20
            y: 60
            width: parent.width - 40
            height: parent.height - 76
            spacing: 12

            // profileErrors banner
            Rectangle {
                visible: dlg.errKeys.length > 0
                width: parent.width
                height: errCol.implicitHeight + 14
                radius: 5
                color: Qt.alpha(dlg.theme.warn, 0.14)
                border.width: 1
                border.color: Qt.alpha(dlg.theme.warn, 0.65)
                Column {
                    id: errCol
                    x: 12; y: 7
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
                        onClicked: {
                            dlg.diffSlug = "";
                            dlg.diffRows = [];
                        }
                    }
                }
                Flickable {
                    y: diffHead.height
                    width: parent.width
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
            }

            // Inline Import TOML Panel
            Rectangle {
                id: importPanel
                objectName: "profileImportPanel"
                visible: dlg.importOpen
                width: parent.width
                height: 150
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
                            width: parent.width - 420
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
                                    dlg.showBanner(dlg.t("profile.import_ok", "Профиль импортирован"));
                                }
                            }
                        }
                    }
                    Rectangle {
                        width: parent.width
                        height: 100
                        radius: 4
                        color: dlg.theme.graphBg
                        border.width: 1
                        border.color: impEdit.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                        clip: true
                        Flickable {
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
                    }
                }
            }

            // Profile list
            Rectangle {
                width: parent.width
                height: Math.max(120, parent.height
                    - (dlg.errKeys.length > 0 ? errCol.implicitHeight + 26 : 0)
                    - (diffPanel.visible ? diffPanel.height + 12 : 0)
                    - (importPanel.visible ? importPanel.height + 12 : 0)
                    - 146)
                radius: 6
                color: dlg.theme.graphBg
                border.width: 1
                border.color: dlg.theme.menuBorder
                clip: true

                Flickable {
                    anchors.fill: parent
                    anchors.margins: 8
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
                                readonly property bool isBuiltin: !!modelData.builtin
                                readonly property bool active: modelData.active !== undefined ? modelData.active
                                                              : (title === dlg.sc3.profile || (slug !== "" && slug === dlg.sc3.profile))
                                width: pList.width
                                height: 58
                                radius: 5
                                color: active ? Qt.alpha(dlg.theme.accent, 0.1) : dlg.theme.drawerCard
                                border.width: 1
                                border.color: active ? dlg.theme.accent : dlg.theme.drawerCardEdge

                                Column {
                                    x: 12
                                    width: Math.max(120, parent.width - actionRow.width - 28)
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 2
                                    Row {
                                        spacing: 8
                                        Text {
                                            text: pRow.title
                                            color: dlg.theme.menuText
                                            font.family: dlg.theme.fontUi
                                            font.pixelSize: dlg.ts + 0.5
                                            font.bold: true
                                        }
                                        Rectangle {
                                            height: 18
                                            width: bLbl.implicitWidth + 10
                                            radius: 9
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
                                        text: pRow.desc
                                        color: dlg.theme.menuDim
                                        font.family: dlg.theme.fontUi
                                        font.pixelSize: dlg.ts - 1.5
                                    }
                                }

                                Row {
                                    id: actionRow
                                    anchors.right: parent.right
                                    anchors.rightMargin: 10
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 5
                                    DlgBtn {
                                        objectName: "profileDiffBtn-" + pRow.slug
                                        visible: pRow.slug !== ""
                                        implicitWidth: 64
                                        text: dlg.t("profile.diff", "Diff")
                                        onClicked: dlg.openDiffFor(pRow.slug, pRow.title)
                                    }
                                    DlgBtn {
                                        objectName: "profileCloneBtn-" + pRow.slug
                                        visible: pRow.slug !== ""
                                        implicitWidth: 64
                                        text: dlg.t("common.clone", "Копия")
                                        onClicked: {
                                            if (!dlg.sc3 || !dlg.sc3.duplicateProfile) return;
                                            const copySlug = dlg.nextCloneSlug(pRow.slug);
                                            dlg.sc3.duplicateProfile(pRow.slug, copySlug, pRow.title + " (copy)");
                                            dlg.showBanner(dlg.t("profile.cloned", "Профиль продублирован"));
                                        }
                                    }
                                    DlgBtn {
                                        objectName: "profileExportBtn-" + pRow.slug
                                        visible: pRow.slug !== ""
                                        implicitWidth: 52
                                        text: "TOML"
                                        onClicked: {
                                            if (!dlg.sc3 || !dlg.sc3.exportProfileToml) return;
                                            const txt = dlg.sc3.exportProfileToml(pRow.slug);
                                            if (txt && dlg.sc3.copyText) {
                                                dlg.sc3.copyText(txt);
                                                dlg.showBanner(dlg.t("profile.export_copied", "TOML скопирован в буфер"));
                                            }
                                        }
                                    }
                                    DlgBtn {
                                        text: dlg.t("profile.apply", "Применить")
                                        primary: true
                                        enabledBtn: dlg.sc3.connected && !dlg.sc3.frozen && dlg.writable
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
                                        visible: !pRow.isBuiltin && pRow.slug !== ""
                                        text: dlg.t("common.delete", "Удалить")
                                        danger: true
                                        onClicked: {
                                            if (dlg.sc3 && dlg.sc3.deleteProfile)
                                                dlg.sc3.deleteProfile(pRow.slug);
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // Save new profile form
            Rectangle {
                width: parent.width
                height: 78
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
                            text: dlg.t("profile.save_as", "Сохранить как…")
                            color: dlg.theme.menuText
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts - 0.5
                            font.bold: true
                        }
                        Text {
                            visible: dlg.slugError !== ""
                            text: dlg.slugError
                            color: dlg.theme.warn
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts - 1.5
                        }
                    }
                    Row {
                        width: parent.width
                        spacing: 8
                        Rectangle {
                            width: 180; height: 30; radius: 4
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
                            width: parent.width - 180 - saveNewBtn.width - 16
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
                        DlgBtn {
                            id: saveNewBtn
                            objectName: "saveProfileBtn"
                            primary: true
                            text: dlg.t("common.save", "Сохранить")
                            enabledBtn: dlg.slugInput.trim() !== ""
                            onClicked: {
                                const sl = dlg.slugInput.trim();
                                const ti = dlg.titleInput.trim() || sl;
                                if (!dlg.validSlug(sl)) {
                                    dlg.slugError = dlg.t("profile.slug", "Имя: a-z, 0-9, -, _");
                                    return;
                                }
                                if (dlg.sc3 && dlg.sc3.saveProfile)
                                    dlg.sc3.saveProfile(sl, ti);
                                dlg.slugInput = "";
                                dlg.titleInput = "";
                                dlg.slugError = "";
                            }
                        }
                    }
                }
            }

            // Bottom row: capture factory + A/B slot B selector
            Item {
                width: parent.width
                height: 34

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
                              ? (dlg.sc3.lang === "en" ? "factory snapshot ready" : "заводской эталон сохранён")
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
    }
}
