import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// One section of Settings: its title with its actions beside it, then its settings in a column that scrolls.
// `goTo` asks the dialog for another section. A section whose title has to stay in place leaves `title` empty and puts
// a `SettingsTitle`, with what stays under it, in `pinned`, above the column.
Item {
    id: page

    property string title
    property string lead: ""
    property alias actions: head.actions
    property alias pinned: top.data
    readonly property bool hasPinned: top.children.length > 0
    default property alias content: body.data

    signal goTo(string key)

    ColumnLayout {
        id: top

        x: column.x
        y: page.hasPinned ? Theme.space_2xl : 0
        width: column.width
        spacing: 0
    }

    Flickable {
        id: flick

        anchors.fill: parent
        anchors.topMargin: page.hasPinned ? top.y + top.height + Theme.space_md : 0
        contentHeight: column.y + column.implicitHeight + Theme.space_2xl
        clip: true
        boundsBehavior: Flickable.StopAtBounds

        ScrollBar.vertical: Scroller {}

        ColumnLayout {
            id: column

            x: Theme.space_2xl + Theme.space_md
            y: page.hasPinned ? 0 : Theme.space_2xl
            width: flick.width - 2 * (Theme.space_2xl + Theme.space_md)
            spacing: Theme.space_md

            SettingsTitle {
                id: head

                visible: page.title !== ""
                title: page.title
                lead: page.lead
            }

            ColumnLayout {
                id: body

                Layout.fillWidth: true
                spacing: Theme.space_md
            }
        }
    }
}
