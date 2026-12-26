import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { NetworkTopology } from './NetworkTopology';

const apiMocks = vi.hoisted(() => ({
  getDatasets: vi.fn(),
  getTopology: vi.fn(),
}));

vi.mock('../services/api', () => ({
  api: {
    getDatasets: apiMocks.getDatasets,
    getTopology: apiMocks.getTopology,
  },
}));

vi.mock('@xyflow/react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@xyflow/react')>();
  return {
    ...actual,
    ReactFlow: ({
      nodes,
      edges,
      fitView,
      minZoom,
      maxZoom,
      className,
    }: {
      nodes: { id: string }[];
      edges: { id: string }[];
      fitView?: boolean;
      minZoom?: number;
      maxZoom?: number;
      className?: string;
    }) => (
      <div
        data-testid="react-flow"
        data-node-count={nodes.length}
        data-edge-count={edges.length}
        data-fit-view={fitView}
        data-min-zoom={minZoom}
        data-max-zoom={maxZoom}
        className={className}
      />
    ),
    Controls: () => null,
    Background: () => null,
    MiniMap: () => null,
  };
});

const availableDataset = {
  id: 'available-dataset',
  original_filename: 'Observed traffic.csv',
  available: true,
  has_ips: true,
};

const unavailableDataset = {
  id: 'historical-dataset',
  original_filename: 'Historical capture.pcap',
  available: false,
  has_ips: true,
};

const validTopology = {
  available: true,
  reason: null,
  total_nodes: 2,
  total_edges: 1,
  nodes: [
    {
      id: '10.0.0.1',
      type: 'default',
      position: { x: 120, y: 80 },
      data: {
        label: '10.0.0.1 (4 flows)',
        ip: '10.0.0.1',
        flow_count: 4,
        is_risk: false,
        threat_level: 'NORMAL',
      },
    },
    {
      id: '10.0.0.2',
      type: 'default',
      position: { x: 320, y: 180 },
      data: {
        label: '10.0.0.2 (2 flows)',
        ip: '10.0.0.2',
        flow_count: 2,
        is_risk: true,
        threat_level: 'CRITICAL',
      },
    },
  ],
  edges: [
    {
      id: 'edge-1',
      source: '10.0.0.1',
      target: '10.0.0.2',
      animated: true,
      label: '2 flows',
      style: { stroke: '#ef4444', strokeWidth: 2 },
    },
  ],
};

describe('NetworkTopology', () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('renders validated graph data responsively with fit and zoom controls', async () => {
    apiMocks.getDatasets.mockResolvedValue([availableDataset, unavailableDataset]);
    apiMocks.getTopology.mockResolvedValue(validTopology);

    render(<NetworkTopology />);

    const flow = await screen.findByTestId('react-flow');
    expect(flow.getAttribute('data-node-count')).toBe('2');
    expect(flow.getAttribute('data-edge-count')).toBe('1');
    expect(flow.getAttribute('data-fit-view')).toBe('true');
    expect(flow.getAttribute('data-min-zoom')).toBe('0.2');
    expect(flow.getAttribute('data-max-zoom')).toBe('2');

    const canvas = screen.getByTestId('topology-canvas');
    expect(canvas.className).toContain('w-full');
    expect(canvas.className).toContain('min-w-0');
    expect(canvas.parentElement?.className).toContain('minmax(0,3fr)');

    fireEvent.click(screen.getByRole('button', { name: 'Refresh topology' }));
    await waitFor(() => {
      expect(apiMocks.getTopology).toHaveBeenCalledTimes(2);
      expect(screen.getByTestId('react-flow').getAttribute('data-node-count')).toBe('2');
      expect(screen.getByTestId('react-flow').getAttribute('data-edge-count')).toBe('1');
    });

    const select = screen.getByRole('combobox', { name: 'Topology dataset' });
    expect(
      (select.querySelector('option[value="historical-dataset"]') as HTMLOptionElement).disabled,
    ).toBe(true);
    fireEvent.change(select, { target: { value: 'historical-dataset' } });
    expect(apiMocks.getTopology).toHaveBeenCalledTimes(2);
  });

  it('shows an explicit empty state without mounting a blank graph', async () => {
    apiMocks.getDatasets.mockResolvedValue([availableDataset]);
    apiMocks.getTopology.mockResolvedValue({
      available: true,
      reason: null,
      nodes: [],
      edges: [],
    });

    render(<NetworkTopology />);

    expect(await screen.findByText('No observed endpoints found')).toBeTruthy();
    expect(screen.queryByTestId('react-flow')).toBeNull();
  });

  it('shows unavailable dataset state and never requests its topology', async () => {
    apiMocks.getDatasets.mockResolvedValue([unavailableDataset]);

    render(<NetworkTopology />);

    expect(await screen.findByText('No registered dataset has an available source file.')).toBeTruthy();
    expect(screen.getByText(/Unavailable dataset records remain preserved/)).toBeTruthy();
    expect(screen.queryByTestId('react-flow')).toBeNull();
    expect(apiMocks.getTopology).not.toHaveBeenCalled();
  });

  it('does not infer dataset availability when the API omits the field', async () => {
    apiMocks.getDatasets.mockResolvedValue([{
      id: 'legacy-dataset',
      original_filename: 'Legacy dataset.csv',
      has_ips: true,
    }]);

    render(<NetworkTopology />);

    expect((await screen.findByRole('alert')).textContent).toContain(
      'Dataset availability information is missing.',
    );
    expect(apiMocks.getTopology).not.toHaveBeenCalled();
    expect(screen.queryByTestId('react-flow')).toBeNull();
  });

  it('shows API failures and retries without displaying fallback graph data', async () => {
    apiMocks.getDatasets.mockResolvedValue([availableDataset]);
    apiMocks.getTopology
      .mockRejectedValueOnce(new Error('request failed'))
      .mockResolvedValueOnce(validTopology);

    render(<NetworkTopology />);

    expect((await screen.findByRole('alert')).textContent).toContain(
      'Could not load network topology. Check the connection and retry.',
    );
    expect(screen.queryByTestId('react-flow')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    const flow = await screen.findByTestId('react-flow');
    expect(flow.getAttribute('data-node-count')).toBe('2');
    expect(flow.getAttribute('data-edge-count')).toBe('1');
    expect(apiMocks.getDatasets).toHaveBeenCalledTimes(2);
    expect(apiMocks.getTopology).toHaveBeenCalledTimes(2);
  });

  it('rejects malformed graph responses instead of rendering partial topology', async () => {
    apiMocks.getDatasets.mockResolvedValue([availableDataset]);
    apiMocks.getTopology.mockResolvedValue({
      available: true,
      reason: null,
      nodes: [
        {
          id: 'invalid-node',
          position: { x: Number.NaN, y: 20 },
          data: { ip: '10.0.0.9' },
        },
      ],
      edges: [],
    });

    render(<NetworkTopology />);

    expect((await screen.findByRole('alert')).textContent).toContain(
      'The topology response was incomplete or invalid. Retry the request.',
    );
    expect(screen.queryByTestId('react-flow')).toBeNull();
    await waitFor(() => {
      expect(apiMocks.getTopology).toHaveBeenCalledTimes(1);
    });
  });
});
