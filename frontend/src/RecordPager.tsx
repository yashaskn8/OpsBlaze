export const recordsPerPage = 12;

export function RecordPager({ page, total, onPage }: { page: number; total: number; onPage: (page: number) => void }) {
  const count = Math.ceil(total / recordsPerPage);
  if (count <= 1) return null;
  return <nav className="record-pager" aria-label="Record pages">
    <span role="status">{page * recordsPerPage + 1}–{Math.min((page + 1) * recordsPerPage, total)} of {total} loaded records</span>
    <button type="button" className="secondary" disabled={page === 0} onClick={() => onPage(page - 1)}>Previous</button>
    <button type="button" className="secondary" disabled={page === count - 1} onClick={() => onPage(page + 1)}>Next</button>
  </nav>;
}
