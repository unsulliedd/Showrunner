import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// The names a translation keeps as they are, for the open place: a field to add one, the title (kept unless taken
// out here), and every name the place keeps or receives, each taken out or kept again. `row` is the Kept names row of
// the Subtitles view, so the dialog follows each new view while it is open.
Popup {
    id: popup

    property var row: ({})

    anchors.centerIn: Overlay.overlay
    width: Theme.language_dialog_width / 2
    padding: Theme.space_xl
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    onOpened: {
        field.text = ""
        field.forceActiveFocus()
    }

    Overlay.modal: Rectangle {
        color: Theme.ground
        opacity: Theme.dim_percent / 100
    }

    background: Rectangle {
        radius: Theme.radius_lg
        color: Theme.panel_2
        border.width: Theme.stroke
        border.color: Theme.line_strong
    }

    // One name with its button: take it out, or keep it again.
    component NameRow: RowLayout {
        id: nameRow

        property string text
        property bool off
        signal toggled

        Layout.fillWidth: true
        spacing: Theme.space_md

        UiText {
            Layout.fillWidth: true
            text: nameRow.text
            color: nameRow.off ? Theme.faint : Theme.ink
            font.strikeout: nameRow.off
            elide: Text.ElideRight
        }

        ActionButton {
            kind: "outline"
            size: Theme.row_sm
            iconName: nameRow.off ? "plus" : "x"
            text: Strings.t(nameRow.off ? "subtitles.names.restore" : "subtitles.names.remove")
            enabled: !app.locked
            onClicked: nameRow.toggled()
        }
    }

    contentItem: ColumnLayout {
        spacing: Theme.space_md

        UiText {
            Layout.fillWidth: true
            text: Strings.t("subtitles.names.dialog")
            font.pixelSize: Theme.text_lg
            font.weight: Font.Bold
            Accessible.role: Accessible.Heading
        }

        UiText {
            Layout.fillWidth: true
            text: Strings.t("subtitles.names.dialog_lead")
            color: Theme.muted
            font.pixelSize: Theme.text_sm
            wrapMode: Text.WordWrap
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space_sm

            InputField {
                id: field

                objectName: "nameAdd"
                Layout.fillWidth: true
                label: Strings.t("subtitles.names.add")
                placeholderText: Strings.t("subtitles.names.add")
                enabled: !app.locked
                onAccepted: add.clicked()
            }

            ActionButton {
                id: add

                kind: "primary"
                iconName: "plus"
                text: Strings.t("subtitles.names.add_one")
                enabled: !app.locked && field.text.trim() !== ""
                onClicked: {
                    app.add_translation_name(field.text)
                    field.text = ""
                    field.forceActiveFocus()
                }
            }
        }

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: Theme.stroke
            color: Theme.line
        }

        NameRow {
            objectName: "titleName"
            visible: (popup.row.title ?? "") !== ""
            text: Strings.f("subtitles.names.title_row", {"title": popup.row.title ?? ""})
            off: !(popup.row.title_kept ?? true)
            onToggled: app.toggle_title_name()
        }

        Repeater {
            model: popup.row.items ?? []

            delegate: NameRow {
                required property var modelData

                text: modelData.label
                off: modelData.off
                onToggled: app.toggle_subtitle_item("names", modelData.key)
            }
        }

        UiText {
            visible: (popup.row.items ?? []).length === 0
            text: Strings.t("subtitles.names.none")
            color: Theme.faint
            font.pixelSize: Theme.text_sm
        }

        ActionButton {
            Layout.alignment: Qt.AlignRight
            text: Strings.t("subtitles.names.close")
            onClicked: popup.close()
        }
    }
}
