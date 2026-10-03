document.getElementById('order-form').addEventListener('submit', (e) => {
  e.preventDefault();
  const f = e.target, msg = document.getElementById('msg');
  msg.className = 'error';
  if (!f.name.value.trim()) { msg.textContent = 'Name is required.'; return; }
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(f.email.value)) { msg.textContent = 'Please enter a valid email.'; return; }
  msg.className = 'ok'; msg.textContent = 'Thanks ' + f.name.value + ', your order was sent!';
});
