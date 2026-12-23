import {createContext, useContext, useEffect, useMemo, useState} from 'react';
import {createWorkspaceDataEffects} from '../workspace/model/useWorkspaceDataEffects';
import {createWorkspaceContentActionFactory} from '../workspace/model/workspaceContentActions';

const NoteDrafts = createContext(null);

export function useNoteDraft(key) {
  const [drafts, setDrafts] = useContext(NoteDrafts);
  function setDraft(draft) {
    setDrafts((current) => {
      const next = new Map(current);
      if (draft) next.set(key, draft);
      else next.delete(key);
      return next;
    });
  }
  return [drafts.get(key), setDraft];
}

const WorkspaceContext = createContext(null);

export function WorkspaceProvider({host, children}) {
  if (!host?.api || !host.storage) throw new Error('Workspace host requires an API client and scoped storage.');
  const drafts = useState(() => new Map());
  const runtime = useMemo(() => ({
    host, api: host.api,
    useDataEffects: createWorkspaceDataEffects(host.api),
    createContentActions: createWorkspaceContentActionFactory(host.api),
  }), [host]);
  useEffect(() => () => host.api.dispose(), [host]);
  return <WorkspaceContext.Provider value={runtime}>
    <NoteDrafts.Provider value={drafts}>{children}</NoteDrafts.Provider>
  </WorkspaceContext.Provider>;
}

export function useWorkspaceRuntime() {
  const runtime=useContext(WorkspaceContext);
  if (!runtime) throw new Error('Workspace components must be rendered inside WorkspaceProvider.');
  return runtime;
}
