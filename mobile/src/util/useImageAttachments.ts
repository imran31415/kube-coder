import { useState } from 'react';
import type * as ImagePicker from 'expo-image-picker';
import { uploadTaskImage } from '../api/client';
import { pickLibraryImages } from './imagePicker';

/** A picked image being uploaded so the agent can read it — its saved absolute
 *  path is appended to the outgoing message (same as the Build tab). */
export interface Attachment {
  id: string;
  uri: string;
  asset?: ImagePicker.ImagePickerAsset;
  path?: string;
  status: 'uploading' | 'ready' | 'error';
}

export function useImageAttachments(
  taskId: string,
  onError: (message: string | null) => void,
) {
  const [attachments, setAttachments] = useState<Attachment[]>([]);

  function startAttachmentUpload(id: string, asset: ImagePicker.ImagePickerAsset) {
    uploadTaskImage(taskId, asset)
      .then((path) =>
        setAttachments((a) => a.map((x) => (x.id === id ? { ...x, path, status: 'ready' } : x))),
      )
      .catch((e) => {
        setAttachments((a) => a.map((x) => (x.id === id ? { ...x, status: 'error' } : x)));
        // An error chip can't say *why*, and a full-storage refusal (#556)
        // won't be cured by retrying: the server's message says what to do.
        onError(e instanceof Error ? e.message : 'Image upload failed');
      });
  }

  function uploadAssets(assets: ImagePicker.ImagePickerAsset[]) {
    onError(null);
    for (const asset of assets) {
      const id = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
      setAttachments((a) => [...a, { id, uri: asset.uri, asset, status: 'uploading' }]);
      startAttachmentUpload(id, asset);
    }
  }

  function retryAttachment(id: string) {
    const target = attachments.find((x) => x.id === id);
    if (!target?.asset || target.status !== 'error') return;
    onError(null);
    setAttachments((a) => a.map((x) => (x.id === id ? { ...x, status: 'uploading' } : x)));
    startAttachmentUpload(id, target.asset);
  }

  async function pickImage() {
    const picked = await pickLibraryImages();
    if (!picked.ok) {
      onError(picked.error);
      return;
    }
    if (!picked.canceled) uploadAssets(picked.assets);
  }

  function removeAttachment(id: string) {
    setAttachments((a) => a.filter((x) => x.id !== id));
  }

  function clearAttachments() {
    setAttachments([]);
  }

  return {
    attachments,
    pickImage,
    retryAttachment,
    removeAttachment,
    clearAttachments,
  };
}
