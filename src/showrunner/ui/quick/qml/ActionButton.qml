import QtQuick
import QtQuick.Controls.Basic
import Showrunner

// A button: "primary" fills with the control color, "outline" sits on a raised fill with a border, "ghost" has
// neither until the pointer is over it, and "danger" is an outline in the drop colour, for what removes or deletes.
// A checkable one shows its on state with the control colour on its border.
// `iconAfter` draws the icon after the label, as a button that opens a menu shows its chevron.
AbstractButton {
    id: control

    property string kind: "outline"
    property string iconName: ""
    property bool iconAfter: false
    property int size: Theme.row_md
    // Said after the label in the change colour, as the Review tab's count of files waiting for approval.
    property string badge: ""
    readonly property color ink: !enabled ? Theme.faint : kind === "primary" ? Theme.control_ink
                                : kind === "danger" ? Theme.drop : Theme.ink

    implicitHeight: size
    // From the label's own width, so a button given less room elides its label without a binding loop.
    implicitWidth: label.implicitWidth + (glyph.visible ? glyph.width + content.spacing : 0)
                   + (badgeText.visible ? badgeText.implicitWidth + content.spacing : 0) + 2 * Theme.space_lg
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    Accessible.role: checkable ? Accessible.CheckBox : Accessible.Button
    Accessible.checked: checked
    Accessible.name: text

    background: Rectangle {
        radius: Theme.radius_md
        color: control.kind === "primary" ? (control.enabled ? Theme.control : Theme.panel_3)
             : control.down && control.enabled ? Theme.line
             : control.hovered && control.enabled ? Theme.panel_3
             : control.kind === "danger" && control.enabled ? Theme.drop_soft
             : control.kind === "outline" || control.kind === "danger" ? Theme.panel_2 : "transparent"
        border.width: control.kind === "outline" || control.kind === "danger" || control.visualFocus ? Theme.stroke : 0
        border.color: control.visualFocus || control.checked ? Theme.control
                    : control.kind === "danger" && control.enabled ? Theme.drop : Theme.line_strong
    }

    contentItem: Item {
        implicitHeight: content.implicitHeight

        Row {
            id: content

            anchors.centerIn: parent
            spacing: Theme.space_md
            layoutDirection: control.iconAfter ? Qt.RightToLeft : Qt.LeftToRight

            Icon {
                id: glyph

                anchors.verticalCenter: parent.verticalCenter
                visible: control.iconName !== ""
                name: control.iconName
                color: control.ink
            }

            UiText {
                id: label

                anchors.verticalCenter: parent.verticalCenter
                // The label gives up what the button lacks of its natural width.
                width: Math.min(implicitWidth, implicitWidth + control.width - control.implicitWidth)
                text: control.text
                color: control.ink
                font.weight: control.kind === "primary" ? Font.Medium : Font.Normal
            }

            UiText {
                id: badgeText

                anchors.verticalCenter: parent.verticalCenter
                visible: control.badge !== ""
                text: control.badge
                color: Theme.change
            }
        }
    }
}
