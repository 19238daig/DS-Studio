import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { App as AntApp, ConfigProvider, theme } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { App } from './app/App';
import { useUI } from './shared/state';
import './styles/index.css';
const client = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, staleTime: 10000, refetchOnWindowFocus: true, gcTime: 300000 },
    mutations: { retry: 0 },
  },
});
function Root() {
  const mode = useUI((s) => s.theme);
  const [reducedMotion, setReducedMotion] = useState(
    () => window.matchMedia('(prefers-reduced-motion: reduce)').matches,
  );
  useEffect(() => {
    const media = window.matchMedia('(prefers-reduced-motion: reduce)');
    const update = () => setReducedMotion(media.matches);
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, []);
  useEffect(() => {
    document.documentElement.dataset.theme = mode;
    document
      .querySelector('meta[name="theme-color"]')
      ?.setAttribute('content', mode === 'dark' ? '#16140F' : '#F4F0E6');
  }, [mode]);
  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        algorithm: mode === 'dark' ? theme.darkAlgorithm : theme.defaultAlgorithm,
        token: {
          motion: !reducedMotion,
          colorPrimary: mode === 'dark' ? '#93BFA9' : '#1F5C4D',
          colorLink: mode === 'dark' ? '#ACD2BE' : '#17483C',
          colorText: mode === 'dark' ? '#ECE6D6' : '#26221A',
          colorTextSecondary: mode === 'dark' ? '#A79E8A' : '#6D6455',
          colorTextPlaceholder: mode === 'dark' ? '#857C6A' : '#7C7363',
          colorBgBase: mode === 'dark' ? '#16140F' : '#FCFAF2',
          colorBgContainer: mode === 'dark' ? '#221E16' : '#FCFAF2',
          colorBgElevated: mode === 'dark' ? '#2A251B' : '#FFFDF6',
          colorBorder: mode === 'dark' ? '#453E2E' : '#D6CCB6',
          colorBorderSecondary: mode === 'dark' ? '#332D21' : '#E6DECB',
          colorTextDisabled: mode === 'dark' ? '#6E6759' : '#978D7B',
          colorBgContainerDisabled: mode === 'dark' ? '#2A251B' : '#ECE6D5',
          colorSuccess: mode === 'dark' ? '#8CC7A6' : '#216747',
          borderRadius: 8,
          fontSize: 14,
          controlHeight: 38,
          fontFamily:
            '"SF Pro Text", "Segoe UI Variable", -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei UI", sans-serif',
          colorBgLayout: mode === 'dark' ? '#16140F' : '#F4F0E6',
        },
        components: {
          Button: {
            primaryColor: mode === 'dark' ? '#1A241E' : '#FBF4EA',
            primaryShadow: mode === 'dark' ? '0 2px 0 #3C5444' : '0 2px 0 #154538',
          },
          Select: { optionSelectedBg: mode === 'dark' ? '#26332A' : '#E2EBE0' },
          Table: { headerBg: mode === 'dark' ? '#1C1913' : '#EFEAD9' },
          Input: { activeShadow: mode === 'dark' ? '0 0 0 3px #93BFA92E' : '0 0 0 3px #1F5C4D21' },
        },
      }}
    >
      <AntApp>
        <QueryClientProvider client={client}>
          <App />
        </QueryClientProvider>
      </AntApp>
    </ConfigProvider>
  );
}
createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <Root />
  </React.StrictMode>,
);
