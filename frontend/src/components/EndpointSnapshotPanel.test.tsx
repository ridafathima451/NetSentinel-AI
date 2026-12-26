import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { EndpointSnapshotPanel } from './EndpointSnapshotPanel';

const apiMocks = vi.hoisted(() => ({
  requestEndpointSnapshot: vi.fn(),
}));

vi.mock('../services/api', () => ({
  api: {
    requestEndpointSnapshot: apiMocks.requestEndpointSnapshot,
  },
}));

function snapshot(overrides: Record<string, unknown> = {}) {
  return {
    source_type: 'endpoint_snapshot',
    status: 'complete',
    supported: true,
    complete: true,
    collected_at: '2026-12-20T09:00:00Z',
    collection_duration_ms: 3.25,
    tcp_endpoints: [
      {
        source_type: 'endpoint_snapshot',
        protocol: 'TCP',
        address_family: 4,
        process_id: 4321,
        local_address: '192.0.2.10',
        local_port: 50123,
        remote_address: '198.51.100.20',
        remote_port: 443,
        tcp_state: 5,
        local_scope_id: null,
        remote_scope_id: null,
      },
    ],
    udp_endpoints: [
      {
        source_type: 'endpoint_snapshot',
        protocol: 'UDP',
        address_family: 4,
        process_id: 5678,
        local_address: '192.0.2.10',
        local_port: 5353,
        remote_address: null,
        remote_port: null,
        tcp_state: null,
        local_scope_id: null,
        remote_scope_id: null,
      },
    ],
    table_status: {
      tcp_ipv4: 'complete',
      tcp_ipv6: 'complete',
      udp_ipv4: 'complete',
      udp_ipv6: 'complete',
    },
    diagnostics: {
      reason: null,
      invalid_record_count: 0,
      duplicate_record_count: 0,
      dropped_record_count: 0,
      table_errors: {},
    },
    ...overrides,
  };
}

describe('EndpointSnapshotPanel', () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('manually requests and renders TCP/UDP endpoint metadata distinctly', async () => {
    apiMocks.requestEndpointSnapshot.mockResolvedValue(snapshot());
    render(<EndpointSnapshotPanel />);

    fireEvent.click(screen.getByRole('button', { name: 'Refresh Snapshot' }));

    expect(await screen.findByText('Complete snapshot')).toBeTruthy();
    expect(screen.getByText('192.0.2.10:50123')).toBeTruthy();
    expect(screen.getByText('198.51.100.20:443')).toBeTruthy();
    expect(screen.getByText('Established')).toBeTruthy();
    expect(screen.getByText('4321')).toBeTruthy();
    expect(screen.getByText('Not provided by Windows endpoint table')).toBeTruthy();
    expect(
      screen.getByText(/UDP endpoint tables report local address, port, and owning process only/),
    ).toBeTruthy();
    expect(
      screen.getByText(/Short-lived connections may start and end between refreshes/),
    ).toBeTruthy();
    expect(apiMocks.requestEndpointSnapshot).toHaveBeenCalledTimes(1);
  });

  it('shows a loading state and disables refresh while the request is pending', async () => {
    let resolveRequest!: (value: ReturnType<typeof snapshot>) => void;
    apiMocks.requestEndpointSnapshot.mockReturnValue(
      new Promise<ReturnType<typeof snapshot>>((resolve) => {
        resolveRequest = resolve;
      }),
    );
    render(<EndpointSnapshotPanel />);

    fireEvent.click(screen.getByRole('button', { name: 'Refresh Snapshot' }));

    expect(screen.getByRole('status').textContent).toContain(
      'Reading Windows endpoint tables',
    );
    expect(screen.getByRole('button', { name: 'Reading snapshot…' }).hasAttribute('disabled')).toBe(
      true,
    );
    resolveRequest(snapshot());
    expect(await screen.findByText('Complete snapshot')).toBeTruthy();
  });

  it('shows unsupported and partial states without representing them as complete', async () => {
    apiMocks.requestEndpointSnapshot
      .mockResolvedValueOnce(
        snapshot({
          status: 'unsupported',
          supported: false,
          complete: false,
          collected_at: null,
          tcp_endpoints: [],
          udp_endpoints: [],
          diagnostics: {
            reason: 'Windows endpoint snapshots are only available on Windows.',
            invalid_record_count: 0,
            duplicate_record_count: 0,
            dropped_record_count: 0,
            table_errors: {},
          },
        }),
      )
      .mockResolvedValueOnce(
        snapshot({
          status: 'partial',
          complete: false,
          diagnostics: {
            reason: 'Some endpoint tables were unavailable or incomplete; displayed rows may be partial.',
            invalid_record_count: 0,
            duplicate_record_count: 0,
            dropped_record_count: 1,
            table_errors: { tcp_ipv6: 'permission_denied' },
          },
        }),
      );
    render(<EndpointSnapshotPanel />);

    fireEvent.click(screen.getByRole('button', { name: 'Refresh Snapshot' }));
    expect(await screen.findByText('Unsupported on this system')).toBeTruthy();
    expect(screen.getByText(/No simulated endpoint data is substituted/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Refresh Snapshot' }));
    expect(await screen.findByText('Partial snapshot')).toBeTruthy();
    expect(screen.getByText(/Rows below are only those returned by readable tables/)).toBeTruthy();
  });

  it('shows empty, failed, and request-error states explicitly', async () => {
    apiMocks.requestEndpointSnapshot
      .mockResolvedValueOnce(
        snapshot({
          tcp_endpoints: [],
          udp_endpoints: [],
        }),
      )
      .mockResolvedValueOnce(
        snapshot({
          status: 'failed',
          complete: false,
          tcp_endpoints: [],
          udp_endpoints: [],
          diagnostics: {
            reason: 'Windows endpoint tables could not be read.',
            invalid_record_count: 0,
            duplicate_record_count: 0,
            dropped_record_count: 0,
            table_errors: { tcp_ipv4: 'read_error' },
          },
        }),
      )
      .mockRejectedValueOnce(new Error('Please wait before requesting another endpoint snapshot.'));
    render(<EndpointSnapshotPanel />);

    fireEvent.click(screen.getByRole('button', { name: 'Refresh Snapshot' }));
    expect(await screen.findAllByText('No endpoints were present in this snapshot.')).toHaveLength(2);

    fireEvent.click(screen.getByRole('button', { name: 'Refresh Snapshot' }));
    expect(await screen.findByText('Snapshot unavailable')).toBeTruthy();
    expect(screen.getByText(/No endpoint table could be read/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Refresh Snapshot' }));
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByText(/Please wait before requesting another endpoint snapshot/)).toBeTruthy();
  });
});
