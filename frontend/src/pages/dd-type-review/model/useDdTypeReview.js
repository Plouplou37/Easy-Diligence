import { useEffect, useState } from 'react';
import { ddTypesAPI } from '@/entities/dd-type';

/**
 * A questionnaire read by the AI, the document it was read from, and the links
 * between its questions and the document: { loading, error, ddType, source,
 * fileUrl }. `fileUrl`: the PDF itself, as an object URL released when the
 * page closes; null for the other formats, shown as their blocks.
 */
export const useDdTypeReview = code => {
  const [state, setState] = useState({
    loading: true,
    error: null,
    ddType: null,
    source: null,
    fileUrl: null,
  });

  useEffect(() => {
    let cancelled = false;
    let objectUrl = null;
    Promise.all([ddTypesAPI.structure(code), ddTypesAPI.source(code)])
      .then(async ([structure, source]) => {
        if (source.data.kind === 'pdf') {
          const file = await ddTypesAPI.sourceFile(code);
          objectUrl = URL.createObjectURL(new Blob([file.data], { type: 'application/pdf' }));
        }
        if (cancelled) return;
        setState({
          loading: false,
          error: null,
          ddType: structure.data,
          source: source.data,
          fileUrl: objectUrl,
        });
      })
      .catch(error => {
        if (!cancelled) setState(previous => ({ ...previous, loading: false, error }));
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [code]);

  return state;
};
