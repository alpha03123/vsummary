import {createBrowserTransport,createWorkspaceApi,createScopedStorage} from '@alpha03123/vsummary-workspace-ui';
import {createLocalWorkspaceApi} from '../api/localWorkspaceApi';
import {createLocalWorkspaceEffects} from './model/LocalWorkspaceEffects';
import {createApplicationUpdateStore} from './model/applicationUpdate';
import {createLocalImportActions} from './model/localImportActions';
import {createWorkspaceSettingsActions} from './model/workspaceSettingsActions';
import {defaultLocalUiSettings} from './model/localUiSettings';
import {LocalSettingsPanel,LocalUsagePanel,LocalImportPanel} from './ui/LocalPanels';
import {LocalVersionBadge} from './ui/LocalVersionBadge';
import {LocalHealthBadge} from './ui/LocalHealthBadge';
import {LocalSetupBanner} from './ui/LocalSetupBanner';
import {ExampleCards} from '../examples/ExampleCards';

export function createLocalHost() {
  const transport=createBrowserTransport();
  const coreApi=createWorkspaceApi(transport);
  const api=createLocalWorkspaceApi(coreApi, transport);
  return {
    api:coreApi,
    features:{seriesDigest:true,noteFrames:true},
    applicationUpdate:createApplicationUpdateStore(),
    storage:createScopedStorage('vsummary:local-installation'),
    initialUi:defaultLocalUiSettings,
    Effects:createLocalWorkspaceEffects(api),
    panels:{Settings:LocalSettingsPanel,Usage:LocalUsagePanel,Import:LocalImportPanel},
    renderOnboardingExtra(controller){return <>
      <LocalSetupBanner state={controller.state} onOpenSetup={(tab='setup')=>controller.onOpenSettingsPanel(tab)}/>
      <ExampleCards/>
    </>;},
    createActions(context){return {
      ...createWorkspaceSettingsActions({...context,api}),
      ...createLocalImportActions({...context,api}),
    };},
    renderToolbar(controller){return (
      <div className="flex items-center gap-2">
        <LocalHealthBadge state={controller.state} onOpenSetup={()=>controller.onOpenSettingsPanel('setup')}/>
        <LocalVersionBadge
          settingsOpen={controller.state.settingsPanelOpen}
          onOpenUpdate={()=>controller.onOpenSettingsPanel('update')}
        />
      </div>
    );},
  };
}
