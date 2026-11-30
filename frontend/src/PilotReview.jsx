import React from 'react';

export default function PilotReview({ answers }) {
  if (!answers?.length) return null;
  return <section className="pilot-review" aria-label="내 파일럿 답변 복습">
    <h3>내 파일럿 답변 복습</h3>
    <p>{answers.length === 1 ? '다음 회차를 마치면 두 답변에서 이유를 어떻게 표현했는지 비교할 수 있어요.' : '선택을 뒷받침한 이유와 달라진 표현을 찾아보세요.'}</p>
    <dl>{answers.map(({ round, answer }, i) => <div key={round}>
      <dt>{round}회차 · {i === answers.length - 1 ? '이번 답' : '이전 답'}</dt>
      <dd dir="auto">{answer || '보관된 답변이 없어요.'}</dd>
    </div>)}</dl>
  </section>;
}
