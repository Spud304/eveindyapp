import { describe, expect, it } from 'vitest'
import { isGateResponse } from './client'

describe('isGateResponse', () => {
  it("is the gateway's plain-text 401 or 403", () => {
    expect(isGateResponse(401, 'text/plain')).toBe(true)
    expect(isGateResponse(403, 'text/plain; charset=utf-8')).toBe(true)
  })
  it("is not the app's own JSON or HTML errors", () => {
    expect(isGateResponse(401, 'application/json')).toBe(false) // django-ninja: not signed in
    expect(isGateResponse(403, 'text/html; charset=utf-8')).toBe(false) // Django CSRF failure
    expect(isGateResponse(404, 'text/plain')).toBe(false)
    expect(isGateResponse(401, null)).toBe(false)
  })
})
