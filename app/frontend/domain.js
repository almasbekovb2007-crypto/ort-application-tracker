/* Read-only presentation helpers. All commands and authorization run on Django. */
window.ORT = (() => {
  const formats = {offline:'Очно',online:'Онлайн',hybrid:'Смешанный'};
  const localDay = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Bishkek'});
  const available = c => Math.max(0,c.capacity-c.enrolled);
  function price(c) {
    const today = localDay.format(new Date());
    return Math.round(c.price*(1-(c.discount&&c.discountUntil>=today?c.discount:0)/100)*100)/100;
  }
  function matchingCohorts(course,f={}) {
    return course.cohorts.filter(c=>c.status==='open'&&(!f.format||c.format===f.format)&&(!f.language||c.language===f.language)&&(!f.maxPrice||price(c)<=Number(f.maxPrice))&&(!f.discount||price(c)<c.price)&&(!f.freeSeats||available(c)>0));
  }
  function findCohort(db,id) {
    for(const course of db.courses){const cohort=course.cohorts.find(c=>c.id===Number(id));if(cohort)return {course,cohort};}return null;
  }
  function search(db,f={}) {
    const query=(f.query||'').trim().toLocaleLowerCase('ru');
    const centers = new Map(db.centers.map(center => [center.id, center]));
    const result=db.courses.filter(c=>{
      const center = centers.get(c.centerId);
      return center&&center.status==='approved'&&c.moderation==='approved'&&(!f.center||center.id===Number(f.center))&&(!f.city||center.city===f.city)&&(!f.subject||c.subject===f.subject)&&(!f.favorites||db.favorites.includes(c.id))&&(!query||`${c.title} ${c.subject} ${center.name}`.toLocaleLowerCase('ru').includes(query))&&matchingCohorts(c,f).length;
    });
    return result.sort((a,b)=>{const ac=matchingCohorts(a,f)[0],bc=matchingCohorts(b,f)[0];if(f.sort==='price-asc')return price(ac)-price(bc);if(f.sort==='price-desc')return price(bc)-price(ac);if(f.sort==='date')return ac.start.localeCompare(bc.start);return b.rating-a.rating;});
  }
  return {formats,available,price,matchingCohorts,findCohort,search,rating:(_,c)=>({score:c.rating,count:c.reviews})};
})();
