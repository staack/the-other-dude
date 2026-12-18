// Static instructions remain available when clipboard access is unavailable.
document.querySelectorAll('.agent-task').forEach(panel => {
  const selector = panel.querySelector('select')
  const tasks = panel.querySelectorAll('[data-task]')
  const update = () => {
    for (const task of tasks) {
      task.hidden = !!selector && selector.value !== task.dataset.task
      task.querySelector('[role=status]').textContent = ''
    }
  }
  if (selector) {
    const preferred = new URLSearchParams(location.search).get('proxy')
    if ([...selector.options].some(option => option.value === preferred)) selector.value = preferred
    selector.addEventListener('change', update)
  }
  update()

  for (const task of tasks) {
    const button = task.querySelector('button')
    const text = task.querySelector('textarea')
    const status = task.querySelector('[role=status]')
    button.hidden = false
    button.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(text.value)
        status.textContent = 'Copied'
      } catch {
        text.focus()
        text.select()
        status.textContent = 'Text selected. Use your device’s Copy command.'
      }
    })
  }
})
