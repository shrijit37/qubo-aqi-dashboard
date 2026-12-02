import { useEffect } from 'react'

const EDITABLE = 'input, textarea, select, [contenteditable=""], [contenteditable="true"]'

/**
 * Make the installed dashboard behave like an app rather than a web document:
 * touch/right-click selection handles and long-press context menus are disabled
 * on readings, charts, nav links and other interface text. Form fields keep
 * normal text editing. Keyboard/assistive-tech context menus (the ContextMenu
 * key or Shift+F10) are explicitly allowed so accessibility is preserved.
 */
export default function InteractionHardening() {
  useEffect(() => {
    const isEditable = (target) => target instanceof Element && target.closest(EDITABLE)
    let keyboardMenu = false

    const onKeyDown = (event) => {
      if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) {
        keyboardMenu = true
      }
    }
    const onKeyUp = () => { keyboardMenu = false }
    const onContextMenu = (event) => {
      if (keyboardMenu) {
        keyboardMenu = false
        return
      }
      if (isEditable(event.target)) return
      event.preventDefault()
    }
    const onSelectStart = (event) => { if (!isEditable(event.target)) event.preventDefault() }
    const onDragStart = (event) => { if (!isEditable(event.target)) event.preventDefault() }

    document.addEventListener('keydown', onKeyDown)
    document.addEventListener('keyup', onKeyUp)
    document.addEventListener('contextmenu', onContextMenu)
    document.addEventListener('selectstart', onSelectStart)
    document.addEventListener('dragstart', onDragStart)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('keyup', onKeyUp)
      document.removeEventListener('contextmenu', onContextMenu)
      document.removeEventListener('selectstart', onSelectStart)
      document.removeEventListener('dragstart', onDragStart)
    }
  }, [])

  return null
}
