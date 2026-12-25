import QtQuick

// Drop-down menu of sound profiles, hanging under the header's profile chip.
// Supports both Track 2D rows ({slug, title, description, builtin, active, enabled})
// and legacy/mock rows ({name, note, action?, enabled?, active?}).
Item {
    id: menu
    signal picked()
    signal openManager()
    required property Tokens theme
    required property QtObject sc3
    property int forcedHover: -1
    property int mouseHover: -1

    function t(k, fallback) {
        void(menu.sc3.lang);
        const s = menu.sc3 && menu.sc3.tr ? menu.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }

    readonly property int hovered: forcedHover >= 0 ? forcedHover : mouseHover
    readonly property var profiles: sc3.profiles || []
    readonly property string hint: sc3.profileHint || ""
    readonly property real ts: theme.uiTextSize

    implicitWidth: 310
    implicitHeight: box.height

    Shadow {
        anchors.fill: box
        theme: menu.theme
        radius: box.radius
        offsetY: 10
        blur: 28
        color: "#a0000000"
    }

    Rectangle {
        id: box
        width: parent.width
        height: list.implicitHeight + 12
        radius: menu.theme.uiRadius + 2
        color: menu.theme.menuBg
        border.width: 1
        border.color: menu.theme.menuBorder

        Column {
            id: list
            x: 6
            y: 6
            width: parent.width - 12

            Item {
                visible: menu.profiles.length === 0
                width: list.width
                height: 50
                Column {
                    x: 12
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 3
                    Text {
                        text: menu.t("profile.empty", "Профилей пока нет")
                        color: menu.theme.menuDim
                        font.family: menu.theme.fontUi
                        font.pixelSize: menu.ts + 1
                    }
                    Text {
                        text: menu.t("profile.empty_hint", "появятся вместе с записью в SC3")
                        color: menu.theme.menuDim
                        font.family: menu.theme.fontUi
                        font.pixelSize: menu.ts - 1
                    }
                }
            }

            Repeater {
                model: menu.profiles
                delegate: Rectangle {
                    id: item
                    required property var modelData
                    required property int index
                    readonly property string slug: modelData.slug || ""
                    readonly property string displayName: modelData.title || modelData.name || slug
                    readonly property string displayNote: modelData.description || modelData.note || ""
                    readonly property bool active: modelData.active !== undefined
                        ? modelData.active
                        : (displayName === menu.sc3.profile || (slug !== "" && slug === menu.sc3.profile))
                    readonly property bool allowed: modelData.enabled !== false
                    readonly property bool clickable: allowed && (!!modelData.action || slug !== "")
                    objectName: "profileRow-" + (modelData.action || slug || index)
                    width: list.width
                    height: 50
                    radius: menu.theme.uiRadius
                    opacity: allowed ? 1 : 0.45
                    color: allowed && index === menu.hovered ? menu.theme.menuHover : "transparent"

                    MouseArea {
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: item.clickable ? Qt.PointingHandCursor : Qt.ArrowCursor
                        onContainsMouseChanged: menu.mouseHover = containsMouse ? item.index
                                                : menu.mouseHover === item.index ? -1 : menu.mouseHover
                        onClicked: {
                            if (!item.clickable) return;
                            const action = item.modelData.action || "";
                            const targetSlug = item.slug;
                            menu.picked();
                            if (action !== "" && menu.sc3.profileAction)
                                menu.sc3.profileAction(action);
                            else if (targetSlug !== "" && menu.sc3.applyProfile)
                                menu.sc3.applyProfile(targetSlug);
                        }
                    }
                    Glyph {
                        visible: item.active
                        x: 10
                        anchors.verticalCenter: parent.verticalCenter
                        size: 16
                        stroke: 2.4
                        color: menu.theme.accent
                        strokePath: Icons.check
                    }
                    Column {
                        x: 36
                        width: parent.width - 46
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 2
                        Text {
                            text: item.displayName
                            color: menu.theme.menuText
                            font.family: menu.theme.fontUi
                            font.pixelSize: menu.ts + 0.5
                            font.bold: item.active
                            elide: Text.ElideRight
                            width: parent.width
                        }
                        Text {
                            visible: item.displayNote !== ""
                            text: item.displayNote
                            color: menu.theme.menuDim
                            font.family: menu.theme.fontUi
                            font.pixelSize: menu.ts - 1.5
                            elide: Text.ElideRight
                            width: parent.width
                        }
                    }
                }
            }

            Rectangle {
                width: list.width
                height: 11
                color: "transparent"
                Rectangle { y: 5; x: 8; width: parent.width - 16; height: 1; color: menu.theme.menuBorder }
            }

            Item {
                visible: menu.hint !== ""
                width: list.width
                height: 32
                Glyph {
                    x: 10
                    anchors.verticalCenter: parent.verticalCenter
                    size: 14
                    stroke: 2.2
                    color: menu.theme.menuDim
                    strokePath: Icons.lockStroke
                    fillPath: Icons.lockFill
                }
                Text {
                    x: 34
                    width: parent.width - 42
                    anchors.verticalCenter: parent.verticalCenter
                    text: menu.hint
                    elide: Text.ElideRight
                    color: menu.theme.menuDim
                    font.family: menu.theme.fontUi
                    font.pixelSize: menu.ts - 1.5
                }
            }

            // "Save current..."
            Rectangle {
                objectName: "saveProfileMenuItem"
                width: list.width
                height: 36
                radius: menu.theme.uiRadius
                color: saveRowArea.containsMouse ? menu.theme.menuHover : "transparent"
                Glyph {
                    x: 10
                    anchors.verticalCenter: parent.verticalCenter
                    size: 15
                    stroke: 2.2
                    color: menu.theme.menuText
                    strokePath: Icons.plus
                }
                Text {
                    x: 34
                    anchors.verticalCenter: parent.verticalCenter
                    text: menu.sc3.lang === "en" ? "Save current…" : "Сохранить текущий…"
                    color: menu.theme.menuText
                    font.family: menu.theme.fontUi
                    font.pixelSize: menu.ts
                }
                MouseArea {
                    id: saveRowArea
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: {
                        menu.picked();
                        menu.openManager();
                    }
                }
            }

            // "Manage profiles..."
            Rectangle {
                objectName: "manageProfilesMenuItem"
                width: list.width
                height: 36
                radius: menu.theme.uiRadius
                color: manageRowArea.containsMouse ? menu.theme.menuHover : "transparent"
                Glyph {
                    x: 10
                    anchors.verticalCenter: parent.verticalCenter
                    size: 15
                    stroke: 2.0
                    color: menu.theme.accent
                    strokePath: Icons.pencil
                }
                Text {
                    x: 34
                    anchors.verticalCenter: parent.verticalCenter
                    text: menu.t("profile.manage", "Управление профилями…")
                    color: menu.theme.accent
                    font.family: menu.theme.fontUi
                    font.pixelSize: menu.ts
                    font.bold: true
                }
                MouseArea {
                    id: manageRowArea
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: {
                        menu.picked();
                        menu.openManager();
                    }
                }
            }
        }
    }
}
