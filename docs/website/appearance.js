// Runs before the stylesheets so a saved preference applies on the first paint.
(() => {
  const key = 'tod-site-appearance'
  const root = document.documentElement
  const media = window.matchMedia('(prefers-color-scheme: dark)')
  let choice
  try { choice = localStorage.getItem(key) } catch { /* Storage may be blocked. */ }
  if (choice !== 'dark' && choice !== 'light') choice = null

  function paint() {
    const mode = choice || (media.matches ? 'dark' : 'light')
    root.dataset.theme = mode
    document.querySelector('meta[name="theme-color"]').content = mode === 'dark' ? '#0a2137' : '#143cbd'
    document.querySelectorAll('.appearance button').forEach(button => {
      button.setAttribute('aria-pressed', String(mode === button.dataset.mode))
    })
    document.querySelectorAll('img[data-sonar]').forEach(image => {
      image.dataset.beacon ||= image.getAttribute('src')
      image.src = mode === 'dark' ? image.dataset.sonar : image.dataset.beacon
    })
  }

  paint()
  media.addEventListener('change', paint)
  document.addEventListener('DOMContentLoaded', () => {
    const group = document.createElement('div')
    group.className = 'appearance'
    group.setAttribute('role', 'group')
    group.setAttribute('aria-label', 'Appearance')
    const icons = [
      ['light', 'Beacon', '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.93 4.93l1.42 1.42m11.3 11.3 1.42 1.42M4.93 19.07l1.42-1.42m11.3-11.3 1.42-1.42"/>'],
      ['dark', 'Sonar', '<path d="M20.985 12.486A9 9 0 1 1 11.514 3a7 7 0 0 0 9.471 9.486Z"/>'],
    ]
    for (const [mode, name, icon] of icons) {
      const button = document.createElement('button')
      button.type = 'button'
      button.dataset.mode = mode
      button.title = name + ' · ' + mode
      button.setAttribute('aria-label', button.title)
      button.innerHTML = '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">' + icon + '</svg><span>' + name + '</span>'
      button.addEventListener('click', () => {
        choice = mode
        paint()
        try { localStorage.setItem(key, mode) } catch { /* Keep the in-page selection. */ }
      })
      group.append(button)
    }
    document.querySelector('.nav-inner').append(group)
    paint()

    const dialog = document.getElementById('preview-dialog')
    document.querySelectorAll('.preview-shot').forEach(button => {
      button.addEventListener('click', () => {
        const source = button.querySelector('img')
        const target = dialog.querySelector('img')
        target.src = source.src
        target.alt = source.alt
        dialog.showModal()
      })
    })
  })
})()
