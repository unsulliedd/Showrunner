import QtQuick
import QtQuick.Layouts
import Showrunner

// A section's title with its actions beside it, over the line that says what the section is for.
ColumnLayout {
    id: head

    property string title
    property string lead: ""
    property alias actions: actionRow.data

    Layout.fillWidth: true
    spacing: Theme.space_md

    RowLayout {
        Layout.fillWidth: true
        Layout.bottomMargin: Theme.space_sm
        spacing: Theme.space_md

        UiText {
            Layout.fillWidth: true
            text: head.title
            font.pixelSize: Theme.text_xl
            font.weight: Font.Bold
            Accessible.role: Accessible.Heading
        }

        RowLayout {
            id: actionRow

            spacing: Theme.space_sm
        }
    }

    Hint {
        text: head.lead
        font.pixelSize: Theme.text_md
    }
}
