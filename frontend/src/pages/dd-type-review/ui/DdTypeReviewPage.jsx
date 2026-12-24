import { useEffect, useMemo, useRef, useState } from 'react';
import toast from 'react-hot-toast';
import { useNavigate, useParams } from 'react-router-dom';
import {
  ArrowDownTrayIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  DocumentTextIcon,
  PencilSquareIcon,
} from '@heroicons/react/24/outline';
import { ddTypesAPI, displayQuestionCode } from '@/entities/dd-type';
import { errorMessage } from '@/shared/api';
import {
  Badge,
  Button,
  EmptyState,
  LoadingSpinner,
  PageHeader,
  pageLayout,
  panel,
  sectionHeader,
} from '@/shared/ui';
import { useDdTypeReview } from '../model/useDdTypeReview';

// How a question was checked against the document's own text
// (services/questionnaire_reader.py).
const MATCHES = {
  exact: { label: 'Found', variant: 'success', hint: 'Found word for word in the document' },
  close: {
    label: 'Nearly',
    variant: 'info',
    hint: 'Found with small differences: compare the wording',
  },
  missing: {
    label: 'To check',
    variant: 'warning',
    hint: 'Not found in the document: check it, fix it or delete it',
  },
  unchecked: {
    label: 'Not checked',
    variant: 'neutral',
    hint: 'The document has no text to check against (a scan): compare it by eye',
  },
};
const TO_CHECK = new Set(['close', 'missing', 'unchecked']);

const paneClass = `${panel.base} flex h-[70vh] min-h-0 flex-col overflow-hidden lg:h-[calc(100vh-15rem)]`;
const paneHeader =
  'flex min-h-12 items-center justify-between gap-3 border-b border-border px-4 py-2';

/** Scroll a pane, not the whole page, to show `element` (centred when it is out of view). */
const scrollWithin = (pane, element) => {
  if (!pane || !element) return;
  const top = element.offsetTop;
  const bottom = top + element.offsetHeight;
  if (top >= pane.scrollTop && bottom <= pane.scrollTop + pane.clientHeight) return;
  pane.scrollTo({
    top: Math.max(0, top - (pane.clientHeight - element.offsetHeight) / 2),
    behavior: 'smooth',
  });
};

/** "page 4" for a PDF, "block 12" for the other formats. */
const placeLabel = (kind, location) => (kind === 'pdf' ? `page ${location}` : `block ${location}`);

/**
 * The review of a questionnaire read by the AI: the document on the left, the
 * questions found on the right, linked both ways. A question shows where it is
 * in the document; a place in the document shows the questions found there.
 */
const DdTypeReviewPage = () => {
  const { code } = useParams();
  const navigate = useNavigate();
  const { loading, error, ddType, source, fileUrl } = useDdTypeReview(code);
  const [selected, setSelected] = useState(null); // a question's id
  const [location, setLocation] = useState(null); // the page or block shown
  const [onlyToCheck, setOnlyToCheck] = useState(false);
  const blockRefs = useRef({});
  const questionRefs = useRef({});
  const blocksPane = useRef(null);
  const questionsPane = useRef(null);

  const links = useMemo(
    () => new Map((source?.links || []).map(link => [link.question_id, link])),
    [source]
  );
  // The questions found at each page or block.
  const questionsAt = useMemo(() => {
    const map = new Map();
    for (const link of source?.links || []) {
      if (link.location == null) continue;
      map.set(link.location, [...(map.get(link.location) || []), link.question_id]);
    }
    return map;
  }, [source]);

  useEffect(() => {
    if (source?.kind === 'text' && location != null) {
      scrollWithin(blocksPane.current, blockRefs.current[location]);
    }
  }, [location, source]);

  useEffect(() => {
    if (selected != null) {
      scrollWithin(questionsPane.current, questionRefs.current[selected]);
    }
  }, [selected]);

  if (loading) {
    return (
      <div className="flex h-64 items-center justify-center">
        <LoadingSpinner size="lg" text="Loading the questionnaire and its document…" />
      </div>
    );
  }

  if (error || !ddType || !source) {
    return (
      <div className={pageLayout.container}>
        <EmptyState
          icon={DocumentTextIcon}
          title="Nothing to compare"
          text={errorMessage(error, 'This questionnaire has no document to compare with.')}
          action={
            <Button variant="secondary" onClick={() => navigate('/dd-types')}>
              Back to the questionnaires
            </Button>
          }
        />
      </div>
    );
  }

  const isPdf = source.kind === 'pdf';
  const page = location ?? 1;
  const questions = ddType.sections.flatMap(section => section.questions);
  const matchOf = question => links.get(question.id)?.match;
  const count = match => questions.filter(question => matchOf(question) === match).length;
  const toCheck = questions.filter(question => TO_CHECK.has(matchOf(question))).length;

  const showQuestion = question => {
    setSelected(question.id);
    const link = links.get(question.id);
    if (link?.location != null) setLocation(link.location);
  };

  const showPlace = place => {
    if (place == null) return;
    setLocation(place);
    const found = questionsAt.get(place);
    if (found?.length) setSelected(found[0]);
  };

  const download = async () => {
    try {
      const { data } = await ddTypesAPI.sourceFile(code);
      const url = URL.createObjectURL(data);
      const link = document.createElement('a');
      link.href = url;
      link.download = source.filename;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (failure) {
      toast.error(errorMessage(failure, 'The document could not be downloaded'));
    }
  };

  const selectedLocation = selected != null ? links.get(selected)?.location : null;

  return (
    <div className={pageLayout.container}>
      <PageHeader
        breadcrumb={[{ label: 'Questionnaires', href: '/dd-types' }, { label: ddType.name }]}
        title="Compare with the document"
        subtitle={
          <span className="block max-w-3xl">
            The questions the AI found in{' '}
            <span className="font-medium text-content">{source.filename}</span>, next to the
            document. Click a question to see where it is, or a place in the document to see its
            questions. Fix them in the editor, then validate the questionnaire.
          </span>
        }
        meta={
          <div className="flex flex-wrap items-center gap-1.5">
            {Object.entries(MATCHES).map(([match, { label, variant, hint }]) =>
              count(match) ? (
                <span key={match} title={hint}>
                  <Badge variant={variant} size="sm">
                    {count(match)} {label.toLowerCase()}
                  </Badge>
                </span>
              ) : null
            )}
            {source.unmatched.length > 0 && (
              <Badge variant="warning" size="sm">
                {source.unmatched.length} possibly missed
              </Badge>
            )}
            {ddType.is_validated && (
              <Badge variant="success" size="sm">
                Validated
              </Badge>
            )}
          </div>
        }
        actions={
          <>
            <Button variant="secondary" icon={ArrowDownTrayIcon} onClick={download}>
              Document
            </Button>
            <Button
              variant="primary"
              icon={PencilSquareIcon}
              onClick={() => navigate(`/questions?dd_type_code=${ddType.code}`)}
            >
              {ddType.is_validated ? 'See the questions' : 'Edit the questions'}
            </Button>
          </>
        }
      />

      <div className="grid gap-4 lg:grid-cols-2">
        <section className={paneClass} aria-label="The document">
          <div className={paneHeader}>
            <h2 className="truncate text-sm font-semibold text-content" title={source.filename}>
              {source.filename}
            </h2>
            {isPdf && source.page_count > 0 && (
              <div className="flex shrink-0 items-center gap-1">
                <Button
                  variant="ghost"
                  icon={ChevronLeftIcon}
                  onClick={() => showPlace(Math.max(1, page - 1))}
                  disabled={page <= 1}
                  aria-label="Previous page"
                />
                <span className="text-xs tabular-nums text-content-secondary">
                  Page {page} / {source.page_count}
                </span>
                <Button
                  variant="ghost"
                  icon={ChevronRightIcon}
                  onClick={() => showPlace(Math.min(source.page_count, page + 1))}
                  disabled={page >= source.page_count}
                  aria-label="Next page"
                />
              </div>
            )}
          </div>
          {isPdf ? (
            <iframe
              key={page}
              title={`${source.filename}, page ${page}`}
              src={`${fileUrl}#page=${page}&navpanes=0&view=FitH`}
              className="min-h-0 w-full flex-1 border-0 bg-surface-bg"
            />
          ) : (
            <ol ref={blocksPane} className="relative min-h-0 flex-1 overflow-y-auto p-2 text-sm">
              {source.blocks.map((block, index) => {
                const found = questionsAt.get(index) || [];
                const active = location === index || selectedLocation === index;
                return (
                  <li
                    key={index}
                    ref={element => {
                      blockRefs.current[index] = element;
                    }}
                  >
                    <button
                      type="button"
                      onClick={() => showPlace(index)}
                      className={`flex w-full items-start gap-3 rounded-md border px-2 py-1.5 text-left transition-colors ${
                        active
                          ? 'border-primary bg-primary-dark'
                          : 'border-transparent hover:bg-surface-hover'
                      }`}
                    >
                      <span className="w-8 shrink-0 pt-0.5 text-right font-mono text-xs tabular-nums text-content-muted">
                        {index}
                      </span>
                      <span
                        className={`min-w-0 flex-1 whitespace-pre-wrap ${
                          found.length ? 'text-content' : 'text-content-secondary'
                        }`}
                      >
                        {block}
                      </span>
                      {found.length > 0 && (
                        <span
                          className="shrink-0 pt-0.5 text-xs tabular-nums text-content-muted"
                          title={`${found.length} question${found.length === 1 ? '' : 's'} found here`}
                        >
                          {found.length} Q
                        </span>
                      )}
                    </button>
                  </li>
                );
              })}
            </ol>
          )}
        </section>

        <section className={paneClass} aria-label="The questions found">
          <div className={paneHeader}>
            <h2 className="text-sm font-semibold text-content">
              Questions found{' '}
              <span className="font-normal tabular-nums text-content-muted">
                ({questions.length})
              </span>
            </h2>
            <label className="flex shrink-0 cursor-pointer items-center gap-2 text-xs text-content-secondary">
              <input
                type="checkbox"
                checked={onlyToCheck}
                onChange={event => setOnlyToCheck(event.target.checked)}
              />
              Only those to check ({toCheck})
            </label>
          </div>
          <div ref={questionsPane} className="relative min-h-0 flex-1 overflow-y-auto p-2">
            {ddType.sections.map(section => {
              const shown = section.questions.filter(
                question => !onlyToCheck || TO_CHECK.has(matchOf(question))
              );
              if (!shown.length) return null;
              return (
                <div key={section.id} className="mb-4">
                  <h3 className="sticky top-0 z-10 bg-surface px-2 py-1.5 text-xs font-semibold uppercase tracking-[0.06em] text-content-muted">
                    {section.section_code} · {section.title}
                  </h3>
                  <ul className="space-y-1">
                    {shown.map(question => {
                      const link = links.get(question.id);
                      const match = MATCHES[link?.match];
                      const isSelected = selected === question.id;
                      return (
                        <li
                          key={question.id}
                          ref={element => {
                            questionRefs.current[question.id] = element;
                          }}
                        >
                          <button
                            type="button"
                            aria-pressed={isSelected}
                            onClick={() => showQuestion(question)}
                            className={`w-full rounded-md border px-3 py-2 text-left transition-colors ${
                              isSelected
                                ? 'border-primary bg-primary-dark'
                                : 'border-transparent hover:bg-surface-hover'
                            }`}
                          >
                            <span className="flex items-start gap-2">
                              <code className="mt-0.5 shrink-0 font-mono text-xs text-content-muted">
                                {displayQuestionCode(question.question_code)}
                              </code>
                              <span className="min-w-0 flex-1 text-sm text-content">
                                {question.question_text}
                              </span>
                            </span>
                            <span className="mt-1.5 flex flex-wrap items-center gap-2">
                              {match ? (
                                <span title={match.hint}>
                                  <Badge variant={match.variant} size="sm">
                                    {match.label}
                                  </Badge>
                                </span>
                              ) : (
                                <span title="Added after the import: not read from the document">
                                  <Badge variant="neutral" size="sm">
                                    Added by hand
                                  </Badge>
                                </span>
                              )}
                              {link?.location != null && (
                                <span className="text-xs text-content-muted">
                                  {placeLabel(source.kind, link.location)}
                                </span>
                              )}
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              );
            })}

            {source.unmatched.length > 0 && !onlyToCheck && (
              <div className="mt-6 border-t border-border pt-4">
                <div className={`${sectionHeader.wrapper} px-2`}>
                  <h3 className={sectionHeader.title}>
                    Possibly missed ({source.unmatched.length})
                  </h3>
                  <span className={sectionHeader.hairline} />
                </div>
                <p className="mt-2 px-2 text-xs text-content-secondary">
                  These lines of the document read like a question, but no question above matches
                  them. Add them in the editor if they are questions.
                </p>
                <ul className="mt-2 space-y-1">
                  {source.unmatched.map(line => (
                    <li key={`${line.location}-${line.text}`}>
                      <button
                        type="button"
                        onClick={() => showPlace(line.location)}
                        className="w-full rounded-md border border-transparent px-3 py-2 text-left transition-colors hover:bg-surface-hover"
                      >
                        <span className="block text-sm text-content">{line.text}</span>
                        {line.location != null && (
                          <span className="text-xs text-content-muted">
                            {placeLabel(source.kind, line.location)}
                          </span>
                        )}
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </section>
      </div>
    </div>
  );
};

export default DdTypeReviewPage;
