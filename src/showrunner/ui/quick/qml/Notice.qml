import QtQuick
import Showrunner

// What an action did, in a box of its tone: "add" done, "change" done in part, "drop" not done. Hidden while empty.
Rectangle {
    id: box

    property var notice: ({})
    readonly property string tone: notice.tone || ""
    readonly property color ink: tone === "add" ? Theme.add : tone === "drop" ? Theme.drop : Theme.change

    visible: tone !== ""
    implicitHeight: said.implicitHeight + 2 * Theme.space_md
    radius: Theme.radius_md
    color: tone === "add" ? Theme.add_soft : tone === "drop" ? Theme.drop_soft : Theme.change_soft
    border.width: Theme.stroke
    border.color: ink

    UiText {
        id: said

        objectName: box.objectName + "Text"
        x: Theme.space_lg
        y: Theme.space_md
        width: parent.width - 2 * Theme.space_lg
        text: box.notice.text || ""
        color: box.ink
        wrapMode: Text.Wrap
        elide: Text.ElideNone
    }
}
