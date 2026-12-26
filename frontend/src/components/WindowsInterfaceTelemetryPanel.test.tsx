import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { WindowsInterfaceTelemetryPanel } from './WindowsInterfaceTelemetryPanel';

const apiMocks = vi.hoisted(() => ({
  getWindowsTelemetryInterfaces: vi.fn(),
  getWindowsTelemetryLatest: vi.fn(),
  startWindowsTelemetry: vi.fn(),
  stopWindowsTelemetry: vi.fn(),
}));

vi.mock('../services/api', () => ({
  api: {
    getWindowsTelemetryInterfaces: apiMocks.getWindowsTelemetryInterfaces,
    getWindowsTelemetryLatest: apiMocks.getWindowsTelemetryLatest,
    startWindowsTelemetry: apiMocks.startWindowsTelemetry,
    stopWindowsTelemetry: apiMocks.stopWindowsTelemetry,
  },
}));

const interfaceId = 'opaqueInterfaceId_123456789';

function inventory(overrides: Record<string, unknown> = {}) {
  return {
    source_type: 'windows_interface_counters',
    supported: true,
    complete: true,
    status: 'available',
    interfaces: [
      {
        interface_id: interfaceId,
        label: 'Ethernet',
        operational_status: 'up',
        selectable: true,
      },
    ],
    error_code: null,
    message: null,
    ...overrides,
  };
}

function measurement(overrides: Record<string, unknown> = {}) {
  return {
    source_type: 'windows_interface_counters',
    measurement_type: 'per_interface_counter_delta',
    interface_id: interfaceId,
    interface_label: 'Ethernet',
    operational_status: 'up',
    observed_at: '2026-12-20T09:00:00Z',
    interval_seconds: 2,
    measurement_status: 'measured',
    incoming_bytes_per_second: 1024,
    outgoing_bytes_per_second: 512,
    incoming_packets_per_second: 12,
    outgoing_packets_per_second: 6,
    ...overrides,
  };
}

function session(overrides: Record<string, unknown> = {}) {
  return {
    source_type: 'windows_interface_counters',
    supported: true,
    session_state: 'not_started',
    session_active: false,
    selected_interface_id: null,
    selected_interface_label: null,
    selected_interface_status: null,
    selected_interface_available: null,
    poll_interval_seconds: 2,
    started_at: null,
    last_poll_at: null,
    last_successful_measurement_at: null,
    poll_count: 0,
    poll_error_count: 0,
    latest_measurement: null,
    error_code: null,
    message: 'Select an interface and start telemetry to begin polling.',
    ...overrides,
  };
}

describe('WindowsInterfaceTelemetryPanel', () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('shows loading until interface and current session status are fetched', async () => {
    let resolveInterfaces!: (value: ReturnType<typeof inventory>) => void;
    let resolveLatest!: (value: ReturnType<typeof session>) => void;
    apiMocks.getWindowsTelemetryInterfaces.mockReturnValue(
      new Promise((resolve) => {
        resolveInterfaces = resolve;
      }),
    );
    apiMocks.getWindowsTelemetryLatest.mockReturnValue(
      new Promise((resolve) => {
        resolveLatest = resolve;
      }),
    );

    render(<WindowsInterfaceTelemetryPanel />);

    expect(screen.getByRole('status').textContent).toContain(
      'Loading Windows interface options',
    );
    resolveInterfaces(inventory());
    resolveLatest(session());
    expect(await screen.findByLabelText('Interface')).toBeTruthy();
  });

  it('shows an explicit empty and stopped state without starting automatically', async () => {
    apiMocks.getWindowsTelemetryInterfaces.mockResolvedValue(
      inventory({ interfaces: [] }),
    );
    apiMocks.getWindowsTelemetryLatest.mockResolvedValue(
      session({ session_state: 'stopped', message: 'The session is stopped.' }),
    );
    render(<WindowsInterfaceTelemetryPanel />);

    expect(await screen.findByText('No Windows interfaces are currently available.')).toBeTruthy();
    expect(screen.getByText(/Telemetry is stopped/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Start telemetry' }).hasAttribute('disabled')).toBe(
      true,
    );
    expect(apiMocks.startWindowsTelemetry).not.toHaveBeenCalled();
  });

  it('starts only on explicit action, displays measured rates, and stops cleanly', async () => {
    apiMocks.getWindowsTelemetryInterfaces.mockResolvedValue(inventory());
    apiMocks.getWindowsTelemetryLatest.mockResolvedValue(session());
    apiMocks.startWindowsTelemetry.mockResolvedValue(
      session({
        session_state: 'running',
        session_active: true,
        selected_interface_id: interfaceId,
        latest_measurement: measurement(),
        poll_count: 2,
        last_successful_measurement_at: '2026-12-20T09:00:00Z',
      }),
    );
    apiMocks.stopWindowsTelemetry.mockResolvedValue(
      session({ session_state: 'stopped', message: 'Telemetry stopped.' }),
    );
    render(<WindowsInterfaceTelemetryPanel />);

    fireEvent.click(await screen.findByRole('button', { name: 'Start telemetry' }));

    expect(await screen.findByText('1024.00 bytes/s')).toBeTruthy();
    expect(screen.getByText('512.00 bytes/s')).toBeTruthy();
    expect(screen.getByText('12.00 packets/s')).toBeTruthy();
    expect(screen.getByText('6.00 packets/s')).toBeTruthy();
    expect(screen.getByText(/Interface-level measurements, not per-flow monitoring/)).toBeTruthy();
    expect(apiMocks.startWindowsTelemetry).toHaveBeenCalledWith(interfaceId);

    fireEvent.click(screen.getByRole('button', { name: 'Stop telemetry' }));
    expect(await screen.findByText(/Telemetry is stopped/)).toBeTruthy();
    expect(apiMocks.stopWindowsTelemetry).toHaveBeenCalledTimes(1);
  });

  it('does not present baseline or reset measurements as zero', async () => {
    apiMocks.getWindowsTelemetryInterfaces.mockResolvedValue(inventory());
    apiMocks.getWindowsTelemetryLatest
      .mockResolvedValueOnce(
        session({
          session_state: 'running',
          session_active: true,
          latest_measurement: measurement({
            measurement_status: 'baseline',
            incoming_bytes_per_second: null,
            outgoing_bytes_per_second: null,
            incoming_packets_per_second: null,
            outgoing_packets_per_second: null,
          }),
        }),
      )
      .mockResolvedValueOnce(
        session({
          session_state: 'running',
          session_active: true,
          latest_measurement: measurement({
            measurement_status: 'counter_reset_or_wrap',
            incoming_bytes_per_second: null,
            outgoing_bytes_per_second: null,
            incoming_packets_per_second: null,
            outgoing_packets_per_second: null,
          }),
        }),
      );
    const firstRender = render(<WindowsInterfaceTelemetryPanel />);

    expect(await screen.findByText(/Baseline collected/)).toBeTruthy();
    expect(screen.getAllByText('Unavailable')).toHaveLength(4);
    expect(apiMocks.startWindowsTelemetry).not.toHaveBeenCalled();

    firstRender.unmount();
    render(<WindowsInterfaceTelemetryPanel />);
    expect(await screen.findByText(/Counter decrease detected/)).toBeTruthy();
    expect(screen.getAllByText('Unavailable')).toHaveLength(4);
  });

  it('shows unsupported and failed-poll states explicitly', async () => {
    apiMocks.getWindowsTelemetryInterfaces
      .mockResolvedValueOnce(
        inventory({
          supported: false,
          complete: false,
          status: 'unsupported',
          interfaces: [],
          error_code: 'unsupported_platform',
        }),
      )
      .mockResolvedValueOnce(inventory());
    apiMocks.getWindowsTelemetryLatest
      .mockResolvedValueOnce(session({ supported: false, session_state: 'unsupported' }))
      .mockResolvedValueOnce(
        session({
          session_state: 'degraded',
          session_active: true,
          error_code: 'access_denied',
          message: 'The latest interface counter poll failed.',
        }),
      );
    const { unmount } = render(<WindowsInterfaceTelemetryPanel />);
    expect(await screen.findByText(/unsupported on the backend operating system/)).toBeTruthy();

    unmount();
    render(<WindowsInterfaceTelemetryPanel />);
    expect(await screen.findByText(/The latest interface counter poll failed/)).toBeTruthy();
    expect(screen.getByText(/No current measurement is available/)).toBeTruthy();
  });

  it('shows request errors and allows inventory retry', async () => {
    apiMocks.getWindowsTelemetryInterfaces
      .mockRejectedValueOnce(new Error('Authentication required.'))
      .mockResolvedValueOnce(inventory());
    apiMocks.getWindowsTelemetryLatest
      .mockResolvedValueOnce(session())
      .mockResolvedValueOnce(session());
    render(<WindowsInterfaceTelemetryPanel />);

    expect(await screen.findByRole('alert')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Refresh interfaces' }));
    expect(await screen.findByLabelText('Interface')).toBeTruthy();
  });
});
