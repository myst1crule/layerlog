import { Link } from "react-router-dom";
import { api, type DuplicatePair, type DuplicateSide } from "../api";
import { Icon } from "../components/Icon";
import { ConfirmButton, Empty, ErrorBox, Loading, Thumb, useToast } from "../components/ui";
import { useApi, useDocumentTitle } from "../hooks";
import { useLive } from "../live";

export default function DuplicatesPage() {
  useDocumentTitle("Duplicates");
  const live = useLive();
  const toast = useToast();
  const pairs = useApi<DuplicatePair[]>("/organize/duplicates", [live.projectsVersion]);

  const merge = async (from: DuplicateSide, into: DuplicateSide) => {
    try {
      await api.post(`/projects/${from.id}/merge`, { into: into.id });
      toast(`Merged “${from.name}” into “${into.name}”`, "success");
      pairs.reload();
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };
  const dismiss = async (pair: DuplicatePair) => {
    await api.post("/organize/duplicates/dismiss", { a: pair.a.id, b: pair.b.id });
    pairs.reload();
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Possible duplicates</h1>
          <div className="subtitle">
            Models you seem to have twice: the same mesh, the same thumbnail, or almost the same name. Found on this server; no AI involved.
          </div>
        </div>
      </div>
      {pairs.error && <ErrorBox message={pairs.error} onRetry={pairs.reload} />}
      {!pairs.data ? (
        <Loading />
      ) : pairs.data.length === 0 ? (
        <Empty icon="check" title="No duplicates found">
          Models with an identical mesh, matching thumbnails and alike names, or near-identical names show up here.
        </Empty>
      ) : (
        <div className="stack">
          {pairs.data.map((pair) => (
            <div key={`${pair.a.id}-${pair.b.id}`} className="panel dup-pair">
              <div className="dup-head">
                <span className={`suggest-source ${pair.kind === "same" ? "source-rule" : ""}`}>
                  {pair.kind === "same" ? "Same model" : "Probably the same"}
                </span>
                <span className="muted small">{pair.reason}</span>
                <span className="grow" />
                <button className="btn btn-sm btn-ghost" onClick={() => dismiss(pair)}>
                  Not duplicates
                </button>
              </div>
              <div className="dup-sides">
                {[pair.a, pair.b].map((side, i) => {
                  const other = i === 0 ? pair.b : pair.a;
                  return (
                    <div key={side.id} className="dup-side">
                      <Thumb src={side.thumbnail_url} alt="" className="dup-thumb" />
                      <div className="dup-info">
                        <Link to={`/projects/${side.id}`} className="strong ellipsis">
                          {side.name}
                        </Link>
                        <span className="muted small">
                          <Icon name="folder" size={13} /> {side.folder.length ? side.folder.map((p) => p.name).join(" › ") : "Uncategorized"}
                        </span>
                        <span className="muted small">
                          {side.prints} print{side.prints === 1 ? "" : "s"} · {side.files} file{side.files === 1 ? "" : "s"}
                        </span>
                        <ConfirmButton className="btn btn-sm" confirmLabel={`Merge “${other.name}” into this?`} onConfirm={() => merge(other, side)}>
                          <Icon name="link" size={14} /> Keep this one
                        </ConfirmButton>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
