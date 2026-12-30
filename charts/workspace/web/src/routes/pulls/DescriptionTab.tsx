import { getPullConversation, safeHref, type PullComment } from '../../api/pulls';
import { agoLabel } from '../../api/scans';
import { Pill } from '../../components/primitives/Pill';
import { Loaded } from './Loaded';
import { PullText } from './PullText';

/** What the pull request says it does, then what people said about it. */
export function DescriptionTab({ repo, number }: { repo: string; number: number }) {
  return (
    <Loaded
      what="the description"
      load={(fresh) => getPullConversation(repo, number, fresh)}
    >
      {(data) => (
        <>
          {data.description_html ? (
            <>
              <PullText html={data.description_html} />
              {data.description_truncated && (
                <Shortened href={`https://github.com/${repo}/pull/${number}`} />
              )}
            </>
          ) : (
            <p class="pulls-hint muted">No description.</p>
          )}
          {data.comments.length > 0 && (
            <section class="pulls-group" aria-labelledby="pulls-comments-title">
              <h2 class="pulls-group-title" id="pulls-comments-title">
                Comments
                <span class="pulls-group-count">{data.comments.length}</span>
              </h2>
              {data.more > 0 && (
                <p class="pulls-hint muted">{data.more} older ones are on GitHub.</p>
              )}
              <ul class="pulls-comments">
                {data.comments.map((comment) => (
                  <Comment key={comment.url + comment.at} comment={comment} />
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </Loaded>
  );
}

function Comment({ comment }: { comment: PullComment }) {
  const when = comment.at ? agoLabel(Date.parse(comment.at) / 1000) : '';
  const href = safeHref(comment.url);
  return (
    <li class="pulls-comment">
      <p class="pulls-comment-head">
        <strong>{comment.author || 'Someone'}</strong>
        {comment.note && (
          <Pill tone={comment.note === 'Approved' ? 'success' : 'warn'}>{comment.note}</Pill>
        )}
        {href ? (
          <a class="muted" href={href} target="_blank" rel="noreferrer noopener">
            {when || 'Open on GitHub'}
          </a>
        ) : (
          <span class="muted">{when}</span>
        )}
      </p>
      {comment.html && <PullText html={comment.html} />}
      {comment.truncated && <Shortened href={href} />}
    </li>
  );
}

/** Under text whose end was left out for length. */
function Shortened({ href }: { href: string | null }) {
  return (
    <p class="pulls-hint muted">
      {'… shortened, '}
      {href ? (
        <a href={href} target="_blank" rel="noreferrer noopener">
          open on GitHub
        </a>
      ) : (
        'the rest is on GitHub'
      )}
    </p>
  );
}
