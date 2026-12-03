import { useEffect } from 'react'

const EDITABLE = 'input, textarea, select, [contenteditable=""], [contenteditable="true"]'

/**
 * Make the installed dashboard behave like an app rather than a web document:
 * touch/right-click selection handles and long-press context menus are disabled
 * on readings, charts and other interface text. Form fields keep normal text
 * editing, and keyboard/assistive-tech context menus (which arrive with
 * `detail === 0`) are deliberately left untouched.
 */
export default function InteractionHardening() {
  useEffect(() => {
    const onContextMenu = (event) => {
      if (event.detail === 0) return
      if (event.target instanceof Element && event.target.closest(EDITABLE)) return
      event.preventDefault()
    }
    // CSS user-select:none handles text selection, but links and images can
    // still be dragged out of the installed app.
    const onDragStart = (event) => {
      if (event.target instanceof Element && event.target.closest(EDITABLE)) return
      event.preventDefault()
    }
    document.addEventListener('contextmenu', onContextMenu)
    document.addEventListener('dragstart', onDragStart)
    return () => {
      document.removeEventListener('contextmenu', onContextMenu)
      document.removeEventListener('dragstart', onDragStart)
    }
  }, [])

  return null
}
