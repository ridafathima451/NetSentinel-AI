import React, { useState, useEffect, useCallback } from 'react';
import { Sidebar, NavTab } from './components/Sidebar';
import { OverviewDashboard } from './pages/OverviewDashboard';
import { LiveMonitoring } from './pages/LiveMonitoring';
import { TrafficAnalysis } from './pages/TrafficAnalysis';
import { ModelTraining } from './pages/ModelTraining';
import { AlertCenter } from './pages/AlertCenter';
import { ExplainableAI } from './pages/ExplainableAI';
import { IncidentInvestigation } from './pages/IncidentInvestigation';
import { NetworkTopology } from './pages/NetworkTopology';
import { AIAssistant } from './pages/AIAssistant';
import { ReportsAndExports } from './pages/ReportsAndExports';
import { SettingsAndStatus } from './pages/SettingsAndStatus';
import { api } from './services/api';
import { Alert } from './types';
import { signOut } from './auth';

export const App: React.FC = () => {
  const [currentTab, setCurrentTab] = useState<NavTab>('overview');
  const [systemConnected, setSystemConnected] = useState<boolean>(false);
  const [systemError, setSystemError] = useState<string | null>(null);
  const [investigatingAlert, setInvestigatingAlert] = useState<Alert | null>(null);
  const [signOutError, setSignOutError] = useState<string | null>(null);

  const checkHealth = useCallback(async () => {
    try {
      const res = await api.getHealth();
      const connected = res.database_connected && res.status === 'online';
      setSystemConnected(connected);
      setSystemError(connected ? null : 'The API responded, but its database is unavailable.');
    } catch (error) {
      setSystemConnected(false);
      setSystemError(error instanceof Error ? error.message : 'Unable to reach the API.');
    }
  }, []);

  useEffect(() => {
    let isMounted = true;
    api.getHealth()
      .then((res) => {
        if (!isMounted) return;
        const connected = res.database_connected && res.status === 'online';
        setSystemConnected(connected);
        setSystemError(connected ? null : 'The API responded, but its database is unavailable.');
      })
      .catch((error) => {
        if (!isMounted) return;
        setSystemConnected(false);
        setSystemError(error instanceof Error ? error.message : 'Unable to reach the API.');
      });

    const interval = setInterval(checkHealth, 15000);
    return () => {
      isMounted = false;
      clearInterval(interval);
    };
  }, [checkHealth]);

  const handleInvestigateAlert = (alert: Alert) => {
    setInvestigatingAlert(alert);
    setCurrentTab('assistant');
  };

  const renderActivePage = () => {
    switch (currentTab) {
      case 'overview':
        return <OverviewDashboard onNavigate={setCurrentTab} />;
      case 'live':
        return <LiveMonitoring onInvestigateAlert={handleInvestigateAlert} />;
      case 'traffic':
        return <TrafficAnalysis />;
      case 'models':
        return <ModelTraining />;
      case 'alerts':
        return <AlertCenter onInvestigateAlert={handleInvestigateAlert} />;
      case 'explainability':
        return <ExplainableAI />;
      case 'investigations':
        return <IncidentInvestigation />;
      case 'topology':
        return <NetworkTopology />;
      case 'assistant':
        return <AIAssistant initialAlert={investigatingAlert} />;
      case 'reports':
        return <ReportsAndExports />;
      case 'settings':
        return <SettingsAndStatus />;
      default:
        return <OverviewDashboard onNavigate={setCurrentTab} />;
    }
  };

  return (
    <div className="flex min-h-screen bg-cyber-bg text-cyber-textPrimary">
      {/* Sidebar Navigation */}
      <Sidebar
        currentTab={currentTab}
        onSelectTab={setCurrentTab}
        systemConnected={systemConnected}
      />

      {/* Main Content Area */}
      <div className="flex-1 flex flex-col min-w-0">
        {/* Top Header Bar */}
        <header className="h-14 border-b border-cyber-border bg-cyber-surface/70 backdrop-blur-md px-6 flex items-center justify-between sticky top-0 z-40">
          <div className="flex items-center space-x-2 text-xs">
            <span className="text-cyber-textMuted uppercase tracking-wider font-semibold">NetSentinel AI</span>
            <span className="text-cyber-border">/</span>
            <span className="text-white font-medium capitalize">{currentTab.replace('-', ' ')}</span>
          </div>

          <div className="flex items-center space-x-4">
            <button
              type="button"
              onClick={() => {
                void signOut().catch(() => setSignOutError('Could not sign out. Please try again.'));
              }}
              className="text-[11px] text-cyber-textSecondary hover:text-white"
            >
              Sign out
            </button>
            <div className="flex items-center space-x-2 px-2.5 py-1 rounded-full bg-cyber-card border border-cyber-border text-xs">
              <span
                className={`w-2 h-2 rounded-full ${
                  systemConnected ? 'bg-emerald-400 animate-pulse' : 'bg-red-500'
                }`}
              />
              <span
                className="text-cyber-textSecondary text-[11px] font-mono"
                aria-live="polite"
                title={systemError ?? undefined}
              >
                {systemConnected ? 'Backend Connected' : systemError ? 'API unavailable' : 'Connecting to API...'}
              </span>
              {!systemConnected && systemError && (
                <button
                  type="button"
                  onClick={checkHealth}
                  className="text-cyber-accentBlue text-[11px] font-mono hover:underline"
                >
                  Retry
                </button>
              )}
            </div>
          </div>
        </header>
        {signOutError && <p role="alert" className="px-6 pt-3 text-xs text-red-300">{signOutError}</p>}

        {/* Page Container */}
        <main className="flex-1 p-6 max-w-7xl w-full mx-auto">
          {renderActivePage()}
        </main>
      </div>
    </div>
  );
};

export default App;
