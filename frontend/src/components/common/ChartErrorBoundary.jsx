import React from 'react'
import { AlertTriangle, RotateCcw } from 'lucide-react'

/**
 * Isolates chart rendering failures (e.g., Recharts exceptions on unexpected data)
 * so telemetry controls, metrics, and alert workflows stay functional.
 */
export default class ChartErrorBoundary extends React.Component {
  constructor(props) {
    super(props)
    this.state = { hasError: false }
  }

  static getDerivedStateFromError() {
    return { hasError: true }
  }

  componentDidCatch(error, errorInfo) {
    if (import.meta.env?.DEV) {
      console.error('ChartErrorBoundary caught chart rendering error:', error, errorInfo)
    }
  }

  componentDidUpdate(prevProps) {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false })
    }
  }

  handleRetry = () => {
    this.setState({ hasError: false })
  }

  render() {
    if (!this.state.hasError) {
      return this.props.children
    }

    return (
      <div
        role="alert"
        className="h-72 flex flex-col items-center justify-center text-center p-6 border border-dashed border-rose-200 bg-rose-50/40 rounded-xl space-y-3"
      >
        <AlertTriangle className="h-7 w-7 text-rose-600" />
        <div className="space-y-1">
          <p className="text-sm font-mono font-semibold text-rose-900">
            Unable to render telemetry chart
          </p>
          <p className="text-xs text-rose-700 font-sans max-w-md">
            Simulation controls and alert monitoring remain available. Verify incoming telemetry values or retry rendering.
          </p>
        </div>
        <button
          type="button"
          onClick={this.handleRetry}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-rose-200 bg-white text-rose-700 hover:bg-rose-50 text-xs font-mono font-semibold transition-colors"
        >
          <RotateCcw className="h-3.5 w-3.5" />
          <span>Retry chart</span>
        </button>
      </div>
    )
  }
}
