import { api, multipart } from '@/shared/api';
import { invalidateDdTypes } from '../model/ddTypesCache';

// Every change to a DD type changes the cached lists.
const changing = request =>
  request.then(response => {
    invalidateDdTypes();
    return response;
  });

export const ddTypesAPI = {
  create: ddType => changing(api.post('/dd-types/', ddType)),
  update: (ddTypeCode, ddType) => changing(api.put(`/dd-types/${ddTypeCode}`, ddType)),
  delete: ddTypeCode => changing(api.delete(`/dd-types/${ddTypeCode}`)),
  importFromFile: formData => changing(api.post('/dd-types/import', formData, multipart)),
  // Any document, read by the AI: a draft whose document is kept for the review page.
  importWithAi: formData => changing(api.post('/dd-types/import-ai', formData, multipart)),
  structure: ddTypeCode => api.get(`/questions/dd-types/${ddTypeCode}`),
  source: ddTypeCode => api.get(`/dd-types/${ddTypeCode}/source`),
  sourceFile: ddTypeCode =>
    api.get(`/dd-types/${ddTypeCode}/source/file`, { responseType: 'blob' }),
  activate: ddTypeCode => changing(api.post(`/dd-types/${ddTypeCode}/activate`)),
  deactivate: ddTypeCode => changing(api.post(`/dd-types/${ddTypeCode}/deactivate`)),
  validate: ddTypeCode => changing(api.put(`/dd-types/${ddTypeCode}/validate`)),
};
