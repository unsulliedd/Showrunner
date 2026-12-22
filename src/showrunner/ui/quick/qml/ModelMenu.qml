import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// The Model file menu: the models Showrunner brings, each with its size and a line, then a line and Another file… for
// a GGUF of the user's own. `models` are {key, name, size, line, checked}; `own` marks Another file… as chosen.
Menu {
    id: menu

    property var models: []
    property bool own: false

    signal picked(string key)

    padding: Theme.space_sm

    background: Rectangle {
        implicitWidth: Theme.menu_width * 1.5
        radius: Theme.radius_md
        color: Theme.panel_2
        border.width: Theme.stroke
        border.color: Theme.line_strong
    }

    component ModelRow: MenuItem {
        id: row

        property string key
        property string name
        property string size
        property string line
        property bool chosen: false
        property bool groupStart: false

        // The line above the last group belongs to its row, as the menus elsewhere draw it.
        topInset: groupStart ? 2 * Theme.space_sm + Theme.stroke : 0
        topPadding: topInset + Theme.space_sm
        bottomPadding: Theme.space_sm
        leftPadding: Theme.space_md
        rightPadding: Theme.space_md
        implicitWidth: Theme.menu_width * 1.5
        Accessible.name: name
        onTriggered: {
            menu.close()
            menu.picked(key)
        }

        Rectangle {
            visible: row.groupStart
            y: Theme.space_sm
            width: row.width
            height: Theme.stroke
            color: Theme.line
        }

        contentItem: ColumnLayout {
            spacing: Theme.space_xs

            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.space_md

                UiText {
                    Layout.fillWidth: true
                    text: row.name
                    font.weight: Font.DemiBold
                }

                UiText {
                    visible: row.size !== ""
                    text: row.size
                    font.weight: Font.DemiBold
                }
            }

            UiText {
                Layout.fillWidth: true
                text: row.line
                color: Theme.muted
                font.pixelSize: Theme.text_sm
            }
        }

        background: Rectangle {
            y: row.topInset
            height: row.height - row.topInset
            radius: Theme.radius_sm
            color: row.highlighted ? Theme.select : row.chosen ? Theme.panel_3 : "transparent"
        }
    }

    Instantiator {
        model: (menu.models ?? []).length

        delegate: ModelRow {
            required property int index
            // A list that shrinks reaches a row that is gone before the row is.
            readonly property var entry: (menu.models ?? [])[index] ?? ({})

            objectName: "modelRow_" + key
            key: entry?.key ?? ""
            name: entry?.name ?? ""
            size: entry?.size ?? ""
            line: entry?.line ?? ""
            chosen: entry?.checked ?? false
        }

        onObjectAdded: (index, object) => menu.insertItem(index, object)
        onObjectRemoved: (index, object) => menu.removeItem(object)
    }

    ModelRow {
        objectName: "modelRow_own"
        key: "own"
        name: Strings.t("prefs.ai.model_file.other")
        line: Strings.t("prefs.ai.model_file.other.line")
        chosen: menu.own
        groupStart: true
    }
}
