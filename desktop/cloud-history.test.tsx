// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { HashRouter, useLocation, useNavigate } from 'react-router'

import { advanceHistory, WorkspaceHistory, WorkspaceHistoryProvider } from './cloud-history'

afterEach(() => {
  cleanup()
  window.history.replaceState(null, '', '#/')
})

it('starts a renderer-local history, cuts forward on push and preserves it on replace', () => {
  let b = advanceHistory(null, 8, 'POP')
  expect(b).toEqual({ first: 8, index: 8, last: 8 })
  b = advanceHistory(b, 9, 'PUSH')
  b = advanceHistory(b, 10, 'PUSH')
  b = advanceHistory(b, 8, 'POP')
  expect(advanceHistory(b, 8, 'REPLACE')).toEqual({ first: 8, index: 8, last: 10 })
  expect(advanceHistory(b, 9, 'PUSH')).toEqual({ first: 8, index: 9, last: 9 })
  expect(advanceHistory(b, 14, 'POP')).toEqual({ first: 14, index: 14, last: 14 })
  expect(advanceHistory(b, 7, 'POP')).toEqual({ first: 7, index: 7, last: 7 })
  for (const value of [-1, '3', undefined, 5.3, Infinity, null]) expect(advanceHistory(b, value, 'POP')).toBeNull()
})

function Pages() {
  const navigate = useNavigate()
  const location = useLocation()
  return <>
    <WorkspaceHistory key={location.key} />
    <button onClick={() => navigate('/second')}>Second</button>
    <button onClick={() => navigate('/other')}>Other</button>
    <output>{location.pathname}</output>
  </>
}

it('retains both controls when a chat or a workspace page reinstalls the title bar', async () => {
  window.history.replaceState({ idx: 3 }, '', '#/home')
  render(<HashRouter useTransitions={false}><WorkspaceHistoryProvider><Pages /></WorkspaceHistoryProvider></HashRouter>)
  const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement
  expect(button('后退').disabled).toBe(true)
  fireEvent.click(button('Second'))
  expect(button('后退').disabled).toBe(false)
  fireEvent.click(button('后退'))
  await waitFor(() => expect(screen.getByText('/home')).toBeTruthy())
  expect(button('前进').disabled).toBe(false)
  fireEvent.click(button('前进'))
  await waitFor(() => expect(screen.getByText('/second')).toBeTruthy())
  fireEvent.click(button('后退'))
  await waitFor(() => expect(screen.getByText('/home')).toBeTruthy())
  fireEvent.click(button('Other'))
  expect(button('前进').disabled).toBe(true)
})
