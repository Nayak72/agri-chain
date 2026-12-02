import React, { useEffect, useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, Link, useNavigate, useSearchParams } from 'react-router-dom'
import RouteTransition from '../components/layout/RouteTransition'
import { Dialog, DialogContent, DialogTrigger, DialogTitle } from '../components/ui/dialog'
import { MobileNav } from '../components/layout/MobileNav'
import AuthContext from '../context/AuthContext'
import { Tabs, TabsList, TabsTrigger, TabsContent } from '../components/ui/tabs'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function NavigationFixture({ initialEntries = ['/first'] }) {
  return (
    <MemoryRouter initialEntries={initialEntries}>
      <Link to="/second">Next page</Link>
      <Link to="/third">Third page</Link>
      <Routes>
        <Route element={<RouteTransition />}>
          <Route path="/first" element={<h1>First page</h1>} />
          <Route path="/second" element={<h1>Second page</h1>} />
          <Route path="/third" element={<h1>Third page</h1>} />
        </Route>
      </Routes>
    </MemoryRouter>
  )
}

describe('presentation lifecycle', () => {
  it('renders route transitions across pathnames using stable CSS wrapper', async () => {
    const { container } = render(<NavigationFixture />)
    expect(container.querySelector('.route-content')).toBeInTheDocument()
    expect(container.querySelector('.route-enter')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'First page' })).toBeInTheDocument()

    fireEvent.click(screen.getByText('Next page'))
    expect(await screen.findByRole('heading', { name: 'Second page' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'First page' })).not.toBeInTheDocument()
  })

  it('does not remount the routed page when only query parameters change', () => {
    const onMount = vi.fn()
    const onUnmount = vi.fn()

    function QueryPage() {
      const [searchParams, setSearchParams] = useSearchParams()
      const [localNote, setLocalNote] = useState('kept')

      useEffect(() => {
        onMount()
        return () => onUnmount()
      }, [])

      return (
        <div>
          <span data-testid="shipment-param">{searchParams.get('shipmentId') || 'none'}</span>
          <span data-testid="local-note">{localNote}</span>
          <button type="button" onClick={() => setLocalNote('edited')}>Edit note</button>
          <button type="button" onClick={() => setSearchParams({ shipmentId: 'SHIP-2' })}>Select SHIP-2</button>
        </div>
      )
    }

    render(
      <MemoryRouter initialEntries={['/cold-chain?shipmentId=SHIP-1']}>
        <Routes>
          <Route element={<RouteTransition />}>
            <Route path="/cold-chain" element={<QueryPage />} />
          </Route>
        </Routes>
      </MemoryRouter>
    )

    expect(onMount).toHaveBeenCalledTimes(1)
    expect(onUnmount).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('Edit note'))
    expect(screen.getByTestId('local-note')).toHaveTextContent('edited')

    fireEvent.click(screen.getByText('Select SHIP-2'))
    expect(screen.getByTestId('shipment-param')).toHaveTextContent('SHIP-2')
    expect(screen.getByTestId('local-note')).toHaveTextContent('edited')
    expect(onMount).toHaveBeenCalledTimes(1)
    expect(onUnmount).not.toHaveBeenCalled()
  })

  it('supports browser back/forward history and rapid pathname transitions', async () => {
    function Controls() {
      const navigate = useNavigate()
      return (
        <div>
          <button type="button" onClick={() => navigate('/second')}>Go second</button>
          <button type="button" onClick={() => navigate('/third')}>Go third</button>
          <button type="button" onClick={() => navigate(-1)}>Back</button>
          <button type="button" onClick={() => navigate(1)}>Forward</button>
        </div>
      )
    }

    render(
      <MemoryRouter initialEntries={['/first']}>
        <Controls />
        <Routes>
          <Route element={<RouteTransition />}>
            <Route path="/first" element={<h1>First page</h1>} />
            <Route path="/second" element={<h1>Second page</h1>} />
            <Route path="/third" element={<h1>Third page</h1>} />
          </Route>
        </Routes>
      </MemoryRouter>
    )

    // Rapid sequential navigation must end on the latest destination.
    fireEvent.click(screen.getByText('Go second'))
    fireEvent.click(screen.getByText('Go third'))
    expect(await screen.findByRole('heading', { name: 'Third page' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Second page' })).not.toBeInTheDocument()

    // Back and forward history must render matching outlets.
    fireEvent.click(screen.getByText('Back'))
    expect(await screen.findByRole('heading', { name: 'Second page' })).toBeInTheDocument()
    fireEvent.click(screen.getByText('Forward'))
    expect(await screen.findByRole('heading', { name: 'Third page' })).toBeInTheDocument()
  })

  it('navigates reliably when reduced motion is requested', async () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true }))
    render(<NavigationFixture />)
    fireEvent.click(screen.getByText('Next page'))
    expect(await screen.findByRole('heading', { name: 'Second page' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'First page' })).not.toBeInTheDocument()
  })

  it('unlocks scrolling when an open drawer is resized to desktop', () => {
    let resize
    const media = { matches: false, addEventListener: (_, handler) => { resize = handler }, removeEventListener: vi.fn() }
    vi.stubGlobal('matchMedia', () => media)
    function Fixture() {
      const [open, setOpen] = useState(false)
      return <MemoryRouter><AuthContext.Provider value={{ user: { role: 'FARMER' }, can: permission => ['page:dashboard', 'page:farms', 'page:batches', 'page:produce', 'page:orders', 'page:bookings', 'page:shipments', 'page:ledger', 'page:cold-chain'].includes(permission) }}>
        <button onClick={() => setOpen(true)}>Open drawer</button>
        <MobileNav open={open} onClose={() => setOpen(false)} />
      </AuthContext.Provider></MemoryRouter>
    }
    render(<Fixture />)
    fireEvent.click(screen.getByText('Open drawer'))
    expect(document.body.style.overflow).toBe('hidden')
    media.matches = true
    window.addEventListener('resize', resize)
    fireEvent(window, new Event('resize'))
    window.removeEventListener('resize', resize)
    expect(document.body.style.overflow).toBe('')
    expect(document.querySelector('.mobile-presence')).toHaveAttribute('inert')
  })

  it('supports keyboard tabs, skips disabled options and labels the panel', () => {
    render(<Tabs defaultValue="stock"><TabsList>
      <TabsTrigger value="stock">Stock</TabsTrigger>
      <TabsTrigger value="disabled" disabled>Unavailable</TabsTrigger>
      <TabsTrigger value="receipts">Receipts</TabsTrigger>
    </TabsList><TabsContent value="stock">Stock content</TabsContent>
      <TabsContent value="receipts">Receipt content</TabsContent></Tabs>)
    const stock = screen.getByRole('tab', { name: 'Stock' })
    const receipts = screen.getByRole('tab', { name: 'Receipts' })
    stock.focus()
    fireEvent.keyDown(stock, { key: 'ArrowRight' })
    expect(receipts).toHaveFocus()
    expect(receipts).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tabpanel', { name: 'Receipts' })).toHaveTextContent('Receipt content')
    fireEvent.keyDown(receipts, { key: 'ArrowRight' })
    expect(stock).toHaveFocus()
    fireEvent.keyDown(stock, { key: 'End' })
    expect(receipts).toHaveFocus()
    fireEvent.keyDown(receipts, { key: 'Home' })
    expect(stock).toHaveFocus()
  })

  it('retains the dialog for exit motion, restores focus and unlocks scrolling', async () => {
    function Fixture() {
      const [open, setOpen] = useState(false)
      return <Dialog open={open} onOpenChange={setOpen}>
        <DialogTrigger><button>Open form</button></DialogTrigger>
        <DialogContent aria-label="Example form"><DialogTitle>Form</DialogTitle><input aria-label="Name" /></DialogContent>
      </Dialog>
    }
    render(<Fixture />)
    const trigger = screen.getByText('Open form')
    trigger.focus()
    fireEvent.click(trigger)
    expect(screen.getByRole('dialog')).toHaveFocus()
    expect(document.body.style.overflow).toBe('hidden')
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(document.querySelector('[data-closing="true"]')).toBeInTheDocument()
    expect(trigger).toHaveFocus()
    expect(document.body.style.overflow).toBe('')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('keeps the closed mobile drawer inert while preserving role filtering', () => {
    const { container, rerender } = render(<MemoryRouter><AuthContext.Provider value={{ user: { role: 'FARMER' }, can: permission => ['page:dashboard', 'page:farms', 'page:batches', 'page:produce', 'page:orders', 'page:bookings', 'page:shipments', 'page:ledger', 'page:cold-chain'].includes(permission) }}>
      <MobileNav open={false} onClose={() => {}} />
    </AuthContext.Provider></MemoryRouter>)
    expect(container.querySelector('.mobile-presence')).toHaveAttribute('inert')
    expect(screen.queryByText('Manage Users')).not.toBeInTheDocument()
    rerender(<MemoryRouter><AuthContext.Provider value={{ user: { role: 'FARMER' }, can: permission => ['page:dashboard', 'page:farms', 'page:batches', 'page:produce', 'page:orders', 'page:bookings', 'page:shipments', 'page:ledger', 'page:cold-chain'].includes(permission) }}>
      <MobileNav open={true} onClose={() => {}} />
    </AuthContext.Provider></MemoryRouter>)
    expect(container.querySelector('.mobile-presence')).not.toHaveAttribute('inert')
    expect(screen.getByText('Farms')).toBeInTheDocument()
    expect(screen.queryByText('Users')).not.toBeInTheDocument()
  })
})
